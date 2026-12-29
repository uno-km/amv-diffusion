# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""What every amv server has in common: who may connect, what they did, and connectors.

The same file is part of every amv package with a server; it needs only the standard library.

* reach:       ``--network on|off``, ``--api-key``, ``--allow``, ``--block``, ``--rate-limit``
* records:     one line per request in the terminal, JSON lines in a folder, a webhook
* connectors:  ``--connector my_file.py`` adds routes and looks at requests (see ``Connectors``)
"""

import collections
import datetime
import hashlib
import hmac
import html
import http.client
import importlib
import importlib.util
import io
import ipaddress
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT_VERSION = "1.0.0"
LOOPBACK = ("127.0.0.1", "::1", "localhost")
BODY_LIMIT = 64 * 1024 * 1024  # what connectors and --log-content read; larger bodies go to the server unseen
LOGIN_PATH = "/_amv/login"
HANDED_ON = "AMV_SERVER_OPTIONS"
GONE = (ConnectionError, TimeoutError, socket.timeout)  # socket.timeout is a class of its own before Python 3.10
WEBHOOK_EVENTS = ("start", "stop", "client", "request", "refused")


class ServerOptionError(ValueError):
    """An option that cannot be used; the text is for the person who started the server."""


# ---------------------------------------------------------------------------------------------- options

# name: (default, kind). None as a value means "not given", so that saved settings can fill it in.
_FIELDS = {
    "network": ("off", "onoff"),
    "api_key": ("", "text"),
    "allow": ([], "list"),
    "block": ([], "list"),
    "rate_limit": (0, "count"),
    "access_log": ("short", ("off", "short", "full")),
    "log_content": ("off", "onoff"),
    "log_dir": ("", "text"),
    "log_days": (14, "count"),
    "log_max_mb": (50, "count"),
    "connector": ([], "list"),
    "webhook": ("", "text"),
    "webhook_events": ("client,request,refused", "text"),
}


def settings_path(name):
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "amv" / (name + "-server.json")


def default_log_dir(name):
    return Path(os.path.expanduser("~")) / ".amv" / "logs" / name


def add_server_options(parser):
    """The options that all amv servers share. --host and --port stay with the package."""
    g = parser.add_argument_group("access")
    g.add_argument("--network", nargs="?", const="on", choices=["on", "off"], default=None,
                   help="on: other devices of the network can connect. off: this device only (default)")
    g.add_argument("--api-key", default=None, metavar="KEY",
                   help="Ask every client for this key; 'auto' makes one and shows it, 'none' asks for no key (default)")
    g.add_argument("--allow", action="append", default=None, metavar="ADDRESS",
                   help="Only these addresses may connect, for example 192.168.0.12 or 192.168.0.0/24 (repeatable; this device always may)")
    g.add_argument("--block", action="append", default=None, metavar="ADDRESS", help="Refuse these addresses (repeatable)")
    g.add_argument("--rate-limit", type=int, default=None, metavar="N", help="At most N requests a minute per client (0: no limit, default)")
    g = parser.add_argument_group("records")
    g.add_argument("--access-log", choices=["off", "short", "full"], default=None,
                   help="Terminal: short is one line per request (default), full adds sizes, program and status polls")
    g.add_argument("--log-dir", default=None, metavar="FOLDER",
                   help="Folder of the record files (default: ~/.amv/logs/<package>); 'none' writes no file")
    g.add_argument("--log-days", type=int, default=None, metavar="N", help="Delete record files after N days (default: 14, 0: never)")
    g.add_argument("--log-max-mb", type=int, default=None, metavar="N", help="Largest record file of one day in MB (default: 50, 0: no limit)")
    g.add_argument("--log-content", nargs="?", const="on", choices=["on", "off"], default=None,
                   help="Also record what was asked (prompts, messages). Off by default: it is the text of other people")
    g = parser.add_argument_group("connectors")
    g.add_argument("--connector", action="append", default=None, metavar="FILE",
                   help="Python file (or module) with setup(app): own addresses, checks and actions (repeatable)")
    g.add_argument("--webhook", default=None, metavar="URL", help="Send every record as JSON to this address")
    g.add_argument("--webhook-events", default=None, metavar="LIST",
                   help="Which records: start,stop,client,request,refused (default: client,request,refused)")
    g = parser.add_argument_group("settings")
    g.add_argument("--save-settings", action="store_true", help="Keep these access, record and connector options for the next start")
    g.add_argument("--no-settings", action="store_true", help="Start without the saved options")


def _checked(name, value, source):
    kind = _FIELDS[name][1]
    if kind == "onoff":
        value = {True: "on", False: "off"}.get(value, value) if isinstance(value, bool) else value
        kind = ("on", "off")
    if isinstance(kind, tuple):
        if value not in kind:
            raise ServerOptionError("%s: %s must be one of %s" % (source, name, ", ".join(kind)))
    elif kind == "count":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ServerOptionError("%s: %s must be a whole number of 0 or more" % (source, name))
    elif kind == "list":
        if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v for v in value):
            raise ServerOptionError("%s: %s must be a list of texts" % (source, name))
        value = list(value)
    elif not isinstance(value, str):
        raise ServerOptionError("%s: %s must be text" % (source, name))
    return value


class ServerOptions:
    """Checked options. Give them by name; what is missing has its default."""

    def __init__(self, **given):
        unknown = set(given) - set(_FIELDS)
        if unknown:
            raise ServerOptionError("Unknown server options: %s" % ", ".join(sorted(unknown)))
        for name, (default, _) in _FIELDS.items():
            value = given.get(name)
            setattr(self, name, _checked(name, value, "Option") if value is not None else (list(default) if isinstance(default, list) else default))
        self.settings_file = None

        self.key_was_made = self.api_key == "auto"
        if self.key_was_made:
            self.api_key = secrets.token_urlsafe(12)
        elif self.api_key == "none":
            self.api_key = ""
        if self.api_key and not re.fullmatch(r"[\x21-\x7e]+", self.api_key):
            raise ServerOptionError("The API key may have only letters, digits and signs, no spaces")
        self.allow_nets = [_network(a) for a in self.allow]
        self.block_nets = [_network(a) for a in self.block]
        events = [e.strip() for e in self.webhook_events.split(",") if e.strip()]
        wrong = set(events) - set(WEBHOOK_EVENTS)
        if wrong:
            raise ServerOptionError("Unknown webhook events: %s. Known: %s" % (", ".join(sorted(wrong)), ", ".join(WEBHOOK_EVENTS)))
        self.webhook_kinds = frozenset(events)
        if self.webhook and urllib.parse.urlsplit(self.webhook).scheme not in ("http", "https"):
            raise ServerOptionError("The webhook must be an http:// or https:// address")

    @classmethod
    def from_args(cls, name, args):
        """Options of the command line first, then the saved ones, then the defaults."""
        handed = os.environ.pop(HANDED_ON, None)
        if handed:  # started in the background by a program that has checked the options already
            return cls(**json.loads(handed))
        given = {f: getattr(args, f, None) for f in _FIELDS}
        given = {f: v for f, v in given.items() if v is not None}
        path, saved = settings_path(name), {}
        if not getattr(args, "no_settings", False) and path.is_file():
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise ServerOptionError("The saved options %s cannot be read: %s. Start with --no-settings, or delete the file." % (path, error))
            if not isinstance(saved, dict) or set(saved) - set(_FIELDS):
                raise ServerOptionError("The saved options %s have unknown entries. Start with --no-settings, or delete the file." % path)
            saved = {f: _checked(f, v, str(path)) for f, v in saved.items()}
        merged = dict(saved, **given)
        options = cls(**merged)
        if getattr(args, "save_settings", False):
            if merged.get("api_key") == "auto":
                merged["api_key"] = options.api_key  # the same key next time
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_private(path, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
            saved = merged
        options.settings_file = path if saved else None
        return options

    def environment(self):
        """For a server in the background: the same options without the key in its command line."""
        return {HANDED_ON: json.dumps({f: getattr(self, f) for f in _FIELDS})}

    def host(self, wanted="127.0.0.1"):
        """The address to listen on. --network decides; without it, --host of the package does."""
        if self.network == "on":
            return "0.0.0.0" if wanted in LOOPBACK else wanted
        return wanted


def _network(text):
    try:
        return ipaddress.ip_network(text, strict=False)
    except ValueError:
        raise ServerOptionError("'%s' is not an address or a range such as 192.168.0.0/24" % text)


def _write_private(path, text):
    """Only the owner may read the file: it can hold a key."""
    handle = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text)
    if os.name == "posix":
        os.chmod(str(path), 0o600)


# ---------------------------------------------------------------------------------------------- helpers

def clean(text, limit=300):
    """Text of a client for the terminal: no control characters, which could rewrite the screen."""
    text = "".join(c if c.isprintable() else "\\x%02x" % ord(c) for c in str(text)[:limit + 1])
    return text if len(text) <= limit else text[:limit] + "..."


def program_of(agent):
    """'Chrome on Android' out of a User-Agent header."""
    if not agent:
        return "unknown program"
    system = next((s for key, s in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"),
                                    ("Mac OS", "Mac"), ("Linux", "Linux")) if key in agent), "")
    program = next((p for key, p in (("Edg", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Firefox", "Firefox"), ("Chrome", "Chrome"),
                                     ("Safari", "Safari"), ("curl", "curl"), ("python", "Python"), ("node", "Node.js")) if key in agent), "")
    return " on ".join(p for p in (program or clean(agent.split(" ")[0], 40), system) if p)


def lan_address():
    """The address of this device in the network, or None. A UDP connect sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def content_of(body):
    """The question in a JSON request: a prompt, a text, or the last message of a chat."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    messages = data.get("messages")
    if isinstance(messages, list) and messages and isinstance(messages[-1], dict):
        content = messages[-1].get("content")
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "[%s]" % p.get("type"))) for p in content if isinstance(p, dict))
        return str(content)[:2000]
    for name in ("prompt", "input", "text", "question", "content"):
        if isinstance(data.get(name), str):
            return data[name][:2000]
    return None


class Reply:
    """An answer of a connector. ``body``: a dict or list (JSON), text or bytes."""

    def __init__(self, body=b"", status=200, content_type=None, headers=None):
        if isinstance(body, (dict, list)):
            body, content_type = json.dumps(body, ensure_ascii=False).encode("utf-8"), content_type or "application/json; charset=utf-8"
        elif isinstance(body, str):
            body, content_type = body.encode("utf-8"), content_type or "text/plain; charset=utf-8"
        elif not isinstance(body, (bytes, bytearray)):
            raise TypeError("A connector returns a dict, a list, text, bytes or a Reply, not %s" % type(body).__name__)
        self.body, self.status = bytes(body), int(status)
        self.headers = dict(headers or {})
        self.headers.setdefault("Content-Type", content_type or "application/octet-stream")
        for name, value in self.headers.items():
            if re.search(r"[\r\n]", "%s%s" % (name, value)):
                raise ValueError("A header may not have a line break")


class Request:
    """What a connector sees of a request."""

    def __init__(self, handler, action, quiet):
        self._handler = handler
        self._body = None
        self.client = _address(handler.client_address[0])
        self.method = handler.command
        parts = urllib.parse.urlsplit(handler.path)
        self.path = parts.path
        self.query = {k: v[-1] for k, v in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        self.headers = handler.headers
        self.agent = handler.headers.get("User-Agent", "")
        self.action = action
        self.quiet = quiet
        self.started = time.monotonic()
        self.when = datetime.datetime.now().astimezone()
        self.status = 0
        self.sent = 0
        self.outcome = ""   # "refused: ...", "client left", "failed: ..."
        self.content = None

    @property
    def address(self):
        """Path and query without the key."""
        query = "&".join("%s=%s" % (k, "***" if k == "key" else v) for k, v in self.query.items())
        return self.path + ("?" + query if query else "")

    @property
    def body(self):
        """The bytes of the request, or None if they cannot be read here (too large, sent in chunks)."""
        if self._body is None:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if not 0 <= length <= BODY_LIMIT or "Transfer-Encoding" in self.headers:
                return None
            self._replace(self._handler.rfile.read(length) if length else b"")
        return self._body

    @body.setter
    def body(self, value):
        if self.body is None:
            raise ValueError("The body of this request cannot be changed")
        self._replace(bytes(value))
        del self.headers["Content-Length"]
        self.headers["Content-Length"] = str(len(value))

    @property
    def json(self):
        """The JSON object of the request, or None."""
        try:
            return json.loads((self.body or b"").decode("utf-8"))
        except (ValueError, RecursionError):
            return None

    @json.setter
    def json(self, value):
        self.body = json.dumps(value, ensure_ascii=False).encode("utf-8")

    def _replace(self, data):
        self._body = data
        self._handler._kit_put_back(data)


def _from_elsewhere(headers):
    """A page of another web site in the browser of somebody who may use this server."""
    origin = headers.get("Origin")
    return origin is not None and origin.split("://")[-1].lower() != headers.get("Host", "").lower()


def _address(text):
    """The IPv4 address of a client that reaches an IPv6 socket."""
    text = text.split("%")[0]
    return text[7:] if text.startswith("::ffff:") and "." in text else text


# ------------------------------------------------------------------------------------------- connectors

class Connectors:
    """The ``app`` that ``setup(app)`` of a connector file receives.

        def setup(app):
            @app.route("GET", "/hello")
            def hello(request):
                return {"hello": request.client}

            @app.on_request                      # before the server sees it
            def only_short(request):
                if len(request.body or b"") > 100000:
                    return app.reply({"error": "too long"}, 413)

            @app.on_finish                       # after the answer
            def done(record):
                print(record["client"], record["action"], record["status"])

    ``app.on_start`` and ``app.on_stop`` take functions without arguments. ``app.name`` is the package,
    ``app.log(text)`` writes a line into the terminal.
    """

    reply = Reply

    def __init__(self, name, log):
        self.name, self.log = name, log
        self.routes, self.before, self.after, self.starting, self.stopping, self.loaded = {}, [], [], [], [], []

    def route(self, method, path):
        if not path.startswith("/"):
            raise ValueError("The address of a route starts with '/': %r" % path)

        def add(function):
            key = (method.upper(), path)
            if key in self.routes:
                raise ValueError("%s %s is there twice" % key)
            self.routes[key] = function
            return function
        return add

    def on_request(self, function):
        self.before.append(function)
        return function

    def on_finish(self, function):
        self.after.append(function)
        return function

    def on_start(self, function):
        self.starting.append(function)
        return function

    def on_stop(self, function):
        self.stopping.append(function)
        return function

    def load(self, source):
        """A file, or a module name. An unusable connector stops the start: it may be a check that somebody relies on."""
        path = os.path.expanduser(source)
        try:
            if path.endswith(".py") or os.sep in path or "/" in path:
                if not os.path.isfile(path):
                    raise ServerOptionError("The connector file is not there: %s" % path)
                spec = importlib.util.spec_from_file_location("amv_connector_%d" % len(self.loaded), path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            else:
                module = importlib.import_module(path)
            setup = getattr(module, "setup", None)
            if not callable(setup):
                raise ServerOptionError("The connector %s has no function setup(app)" % source)
            setup(self)
        except ServerOptionError:
            raise
        except Exception as error:
            traceback.print_exc(file=sys.stderr)
            raise ServerOptionError("The connector %s cannot be loaded: %s: %s" % (source, type(error).__name__, error))
        self.loaded.append(os.path.basename(path))


# ---------------------------------------------------------------------------------------------- records

class _RecordFiles:
    """One file of JSON lines per day."""

    _NAME = re.compile(r"access-(\d{4}-\d\d-\d\d)\.jsonl")

    def __init__(self, folder, days, max_mb):
        self.folder, self.days, self.limit = Path(folder), days, max_mb * 1024 * 1024
        self._day, self._file, self._size, self._full = None, None, 0, False
        try:
            new = not self.folder.is_dir()
            self.folder.mkdir(parents=True, exist_ok=True)
            if new and os.name == "posix":
                os.chmod(str(self.folder), 0o700)
            self._open(datetime.date.today().isoformat())
        except OSError as error:
            raise ServerOptionError("The records cannot be written to %s: %s. Choose another --log-dir, or 'none'." % (self.folder, error))

    def _open(self, day):
        self.close()
        path = self.folder / ("access-%s.jsonl" % day)
        self._file = os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8")
        self._day, self._size, self._full = day, path.stat().st_size, False
        if self.days:
            oldest = (datetime.date.today() - datetime.timedelta(days=self.days)).isoformat()
            for old in self.folder.iterdir():
                name = self._NAME.fullmatch(old.name)
                if name and name.group(1) < oldest:
                    old.unlink()

    def write(self, record):
        """Returns a warning for the terminal, or None."""
        day = datetime.date.today().isoformat()
        if day != self._day:
            self._open(day)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        if self.limit and self._size + len(line) > self.limit:
            if self._full:
                return None
            self._full = True
            return "The record file of today is full (--log-max-mb); nothing more is written to it today."
        self._file.write(line)
        self._file.flush()
        self._size += len(line.encode("utf-8", "replace"))
        return None

    def close(self):
        if self._file:
            self._file.close()
            self._file = None


class _Webhook:
    """Sends records in the background; a slow receiver never holds up an answer."""

    def __init__(self, url, warn):
        self.url, self.warn, self.lost = url, warn, 0
        self._queue = queue.Queue(maxsize=1000)
        self._thread = threading.Thread(target=self._run, daemon=True, name="amv-webhook")
        self._thread.start()

    def send(self, record):
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            self.lost += 1

    def _run(self):
        told = 0.0
        while True:
            record = self._queue.get()
            if record is None:
                return
            try:
                data = json.dumps(record, ensure_ascii=False).encode("utf-8")
                request = urllib.request.Request(self.url, data=data, headers={"Content-Type": "application/json", "User-Agent": "amv-server"})
                with urllib.request.urlopen(request, timeout=5):
                    pass
            except (OSError, ValueError, http.client.HTTPException) as error:
                self.lost += 1
                if time.monotonic() - told > 60 or not told:
                    told = time.monotonic()
                    self.warn("The webhook does not take the records (%d lost so far): %s" % (self.lost, error))

    def close(self):
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            return
        self._thread.join(timeout=6)


# -------------------------------------------------------------------------------------------------- kit

class ServerKit:
    """Options, records and connectors of one running server.

    ``actions``: {(method, path): "what the client does"}, for readable records; a path may end with ``*``.
    ``quiet``:   paths that pages ask for all the time; only ``--access-log full`` shows them.
    ``open_paths``: paths that need no key (a health check).
    """

    def __init__(self, name, options=None, actions=None, quiet=(), open_paths=()):
        self.name, self.options = name, options or ServerOptions()
        self.actions, self.quiet, self.open_paths = dict(actions or {}), frozenset(quiet), frozenset(open_paths)
        self._lock = threading.Lock()
        self._print_lock = threading.Lock()
        self._cookie = secrets.token_urlsafe(24)
        self._cookie_name = "amv_" + re.sub(r"\W", "_", name)
        self._recent = {}       # client: times of its requests in the last minute
        self._wrong_keys = {}   # client: times of wrong keys in the last minute
        self.clients = collections.OrderedDict()
        self.running = False
        self.connectors = Connectors(name, self.say)
        for source in self.options.connector:
            self.connectors.load(source)
        folder = self.options.log_dir or str(default_log_dir(name))
        self.files = None
        if folder != "none":
            self.files = _RecordFiles(os.path.expanduser(folder), self.options.log_days, self.options.log_max_mb)
        self.webhook = _Webhook(self.options.webhook, self.warn) if self.options.webhook else None

    # -- terminal ---------------------------------------------------------------------------------------

    def say(self, text):
        with self._print_lock:
            print("%s  %s" % (time.strftime("%H:%M:%S"), text), flush=True)

    def warn(self, text):
        with self._print_lock:
            print("%s  [WARN] %s" % (time.strftime("%H:%M:%S"), text), file=sys.stderr, flush=True)

    def banner(self, host, port, page="/"):
        """Lines for the start text of the server."""
        o, lines = self.options, []
        key = "?key=" + urllib.parse.quote(o.api_key, safe="") if o.key_was_made else ""
        lines.append("This device : http://localhost:%d%s%s" % (port, page, key))
        if host in LOOPBACK:
            lines.append("Network     : off (this device only; --network opens it)")
        else:
            address = lan_address() if host in ("0.0.0.0", "::", "") else host
            address = "[%s]" % address if address and ":" in address else address
            lines.append("Network     : on, http://%s:%d%s%s" % (address or "<address of this device>", port, page, key))
        if o.api_key:
            lines.append("Login       : key %s" % (o.api_key if o.key_was_made else "from --api-key"))
        elif host not in LOOPBACK:
            lines.append("Login       : NONE. Everyone on this network can use this server (--api-key auto makes a key)")
        if o.allow:
            lines.append("Only        : %s" % ", ".join(o.allow))
        if o.block:
            lines.append("Blocked     : %s" % ", ".join(o.block))
        if o.rate_limit:
            lines.append("Limit       : %d requests a minute per client" % o.rate_limit)
        content = ", with the text of the requests" if o.log_content == "on" else ""
        lines.append("Records     : terminal %s, files %s%s" % (o.access_log, self.files.folder if self.files else "off", content))
        if self.connectors.loaded:
            lines.append("Connectors  : %s" % ", ".join(self.connectors.loaded))
        if self.webhook:
            lines.append("Webhook     : %s" % urllib.parse.urlsplit(o.webhook).netloc.rsplit("@", 1)[-1])
        if o.settings_file:
            lines.append("Settings    : %s" % o.settings_file)
        return lines

    # -- life -------------------------------------------------------------------------------------------

    def attach(self, handler):
        """The handler class of the server with the kit around it."""
        return type(handler.__name__, (_KitMixin, handler), {"kit": self})

    def start(self, host, port):
        self.running = True
        for function in self.connectors.starting:
            function()
        self._note({"event": "start", "host": host, "port": port})

    def close(self):
        if not self.running:
            return
        self.running = False
        for function in self.connectors.stopping:
            try:
                function()
            except Exception:
                traceback.print_exc(file=sys.stderr)
        self._note({"event": "stop"})
        with self._lock:
            seen = list(self.clients.items())
        if seen and self.options.access_log != "off":
            self.say("%d client%s in this run:" % (len(seen), "" if len(seen) == 1 else "s"))
            for address, c in seen[-20:]:
                self.say("  %-15s  %d requests, %d refused, last %s (%s)" % (address, c["requests"], c["refused"], c["last"], c["program"]))
        if self.webhook:
            self.webhook.close()
        if self.files:
            with self._lock:
                self.files.close()
                self.files = None

    def action_of(self, method, path):
        for (m, p), text in self.actions.items():
            if m == method and (p == path or p.endswith("*") and path.startswith(p[:-1])):
                return text
        return ""

    # -- who may ----------------------------------------------------------------------------------------

    def _refusal(self, request):
        """(status, text) if this client may not use the server now."""
        o = self.options
        try:
            address = ipaddress.ip_address(request.client)
        except ValueError:
            return 403, "Unknown address"
        if any(address in net for net in o.block_nets):
            return 403, "This address is blocked"
        if o.allow_nets and not address.is_loopback and not any(address in net for net in o.allow_nets):
            return 403, "This address is not on the list of the server"
        if o.rate_limit and not request.quiet and self._too_many(self._recent, request.client, o.rate_limit):
            return 429, "Too many requests: the limit is %d a minute" % o.rate_limit
        return None

    def _too_many(self, table, client, limit, count=True):
        now = time.monotonic()
        with self._lock:
            if len(table) > 10000:
                for old in [c for c, t in table.items() if not t or now - t[-1] > 60]:
                    del table[old]
            times = table.setdefault(client, collections.deque())
            while times and now - times[0] > 60:
                times.popleft()
            if len(times) >= limit:
                return True
            if count:
                times.append(now)
            return False

    def _is_key(self, text):
        return hmac.compare_digest(hashlib.sha256(text.encode("utf-8", "replace")).digest(),
                                   hashlib.sha256(self.options.api_key.encode("utf-8")).digest())

    def _login(self, handler, request):
        """True: go on. Otherwise the client has its answer."""
        if not self.options.api_key or request.path in self.open_paths or request.method == "OPTIONS":
            return True
        cookies = dict(p.strip().split("=", 1) for p in request.headers.get("Cookie", "").split(";") if "=" in p)
        if hmac.compare_digest(cookies.get(self._cookie_name, "").encode("utf-8", "replace"), self._cookie.encode("ascii")):
            return True
        given, page = None, None
        bearer = request.headers.get("Authorization", "")
        if bearer.lower().startswith("bearer "):
            given = bearer[7:].strip()
        elif request.headers.get("X-API-Key"):
            given = request.headers["X-API-Key"]
        elif request.method == "POST" and request.path == LOGIN_PATH:
            length = request.headers.get("Content-Length", "")
            form = request.body if length.isdigit() and int(length) <= 4096 else b""
            given, page = urllib.parse.parse_qs((form or b"").decode("utf-8", "replace")).get("key", [""])[0], "/"
        elif request.method == "GET" and "key" in request.query:
            given = request.query["key"]
            rest = urllib.parse.urlencode([(k, v) for k, v in request.query.items() if k != "key"])
            page = "/" + request.path.lstrip("/") + ("?" + rest if rest else "")  # never "//elsewhere"
        if given is not None:
            if self._too_many(self._wrong_keys, request.client, 10, count=False):
                self.refuse(handler, request, 429, "Too many wrong keys: wait a minute")
                return False
            if self._is_key(given):
                if page is None:
                    return True
                request.outcome = "login"
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax" % (self._cookie_name, self._cookie)
                self.answer(handler, Reply(b"", 303, headers={"Location": page, "Set-Cookie": cookie, "Cache-Control": "no-store"}))
                return False
            self._too_many(self._wrong_keys, request.client, 10)
        reason = "Wrong key" if given is not None else "A key is needed"
        if "text/html" in request.headers.get("Accept", ""):
            request.outcome = "refused: " + reason
            self.answer(handler, Reply(_LOGIN_PAGE % {"name": html.escape(self.name), "reason": reason}, 401, "text/html; charset=utf-8",
                                       {"Cache-Control": "no-store"}), unread=True)
        else:
            self.refuse(handler, request, 401, reason + ": send 'Authorization: Bearer KEY'")
        return False

    def admit(self, handler, request):
        """Checks a request before the server sees it. False: it has its answer already."""
        if self.running or not request.quiet:
            self._greet(request)
        refusal = self._refusal(request)
        if refusal:
            self.refuse(handler, request, *refusal)
            return False
        if not self._login(handler, request):
            return False
        if self.options.log_content == "on" and request.method in ("POST", "PUT") and request.body:
            request.content = content_of(request.body)
        try:
            for function in self.connectors.before:
                reply = function(request)
                if reply is not None:
                    request.outcome = "answered by a connector"
                    self.answer(handler, reply, unread=True)
                    return False
            function = self.connectors.routes.get((request.method, request.path))
            if function and _from_elsewhere(request.headers):
                self.refuse(handler, request, 403, "Requests of other web sites are refused")
                return False
            if function:
                request.action = request.action or "connector " + request.path
                request.body  # read it, so that the connection can go on
                reply = function(request)
                self.answer(handler, reply if reply is not None else Reply(b"", 204), unread=True)
                return False
        except GONE:
            raise
        except Exception as error:  # a check that fails must not let the request through
            traceback.print_exc(file=sys.stderr)
            request.outcome = "failed: connector: %s" % type(error).__name__
            if not request.status:
                self.answer(handler, Reply({"error": "A connector of this server failed"}, 500), unread=True)
            return False
        return True

    def refuse(self, handler, request, status, text):
        request.outcome = "refused: " + text
        self.answer(handler, Reply({"error": text}, status), unread=True)

    def answer(self, handler, reply, unread=False):
        if not isinstance(reply, Reply):
            reply = Reply(reply)
        if unread:  # the body may still be on its way: the connection ends after this answer
            handler.close_connection = True
            handler._kit_unread = True
        handler.send_response(reply.status)
        for name, value in reply.headers.items():
            handler.send_header(name, str(value))
        if reply.status != 204:
            handler.send_header("Content-Length", str(len(reply.body)))
        if unread:
            handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command != "HEAD" and reply.body:
            handler.wfile.write(reply.body)

    # -- what they did ----------------------------------------------------------------------------------

    def _greet(self, request):
        with self._lock:
            known = self.clients.get(request.client)
            if known is None:
                if len(self.clients) >= 1000:
                    self.clients.popitem(last=False)
                self.clients[request.client] = {"requests": 0, "refused": 0, "last": "", "program": program_of(request.agent)}
        if known is None:
            if self.options.access_log != "off":
                self.say("+ new client %s (%s)" % (request.client, program_of(request.agent)))
            self._note({"event": "client", "client": request.client, "program": program_of(request.agent)})

    def finished(self, request):
        """Called once for every request, when its answer has ended."""
        if request.quiet and not self.running:  # a server that asks itself whether it is ready
            return
        seconds = time.monotonic() - request.started
        refused = request.outcome.startswith("refused")
        with self._lock:
            c = self.clients.get(request.client)
            if c:
                c["requests"] += 1
                c["refused"] += refused
                c["last"] = time.strftime("%H:%M:%S")
        level = self.options.access_log
        shown = not request.quiet or bool(request.outcome) or request.status >= 400
        record = {"event": "refused" if refused else "request", "client": request.client, "method": request.method, "path": clean(request.address, 1000),
                  "action": request.action or "", "status": request.status, "seconds": round(seconds, 3),
                  "received": int(request.headers.get("Content-Length") or 0) if (request.headers.get("Content-Length") or "0").isdigit() else 0,
                  "sent": request.sent, "agent": clean(request.agent, 300), "outcome": clean(request.outcome)}
        if request.content is not None:
            record["content"] = request.content
        if level == "full" or (level == "short" and shown):
            line = "%-15s  %s  %s %s  %s  %.1f s" % (request.client, request.action or "-", request.method, clean(request.address, 120), request.status or "-", seconds)
            if request.outcome:
                line += "  [%s]" % clean(request.outcome, 120)
            if level == "full":
                line += "  in %d, out %d bytes, %s" % (record["received"], request.sent, program_of(request.agent))
            if request.content:
                line += "\n            \"%s\"" % clean(request.content, 200)
            self.say(line)
        if shown or level == "full":
            self._note(record, request.when)
        for function in self.connectors.after:
            try:
                function(dict(record))
            except Exception:  # the answer is out already
                traceback.print_exc(file=sys.stderr)

    def _note(self, record, when=None):
        record = dict({"time": (when or datetime.datetime.now().astimezone()).isoformat(timespec="milliseconds"), "server": self.name}, **record)
        warning = None
        with self._lock:
            if self.files:
                try:
                    warning = self.files.write(record)
                except (OSError, ValueError) as error:
                    warning = "The record files end here: %s" % error
                    self.files = None
        if warning:
            self.warn(warning)
        if self.webhook and record["event"] in self.options.webhook_kinds:
            self.webhook.send(record)


_LOGIN_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(name)s</title><style>body{font:16px sans-serif;margin:15vh auto;max-width:20em;padding:0 1em}input,button{font:inherit;width:100%%;
box-sizing:border-box;padding:.6em;margin:.4em 0}</style></head><body><h1>%(name)s</h1><p>%(reason)s.</p>
<form method="post" action="/_amv/login"><label>Key <input name="key" type="password" autofocus required></label><button>Open</button></form></body></html>
"""


class _Counted:
    """The answer stream of a handler, with the number of bytes."""

    def __init__(self, stream, handler):
        self._stream, self._handler = stream, handler

    def write(self, data):
        done = self._stream.write(data)
        request = self._handler._kit_request
        if request is not None:
            request.sent += len(data)
        return done

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _KitMixin:
    """Goes in front of a BaseHTTPRequestHandler (ServerKit.attach)."""

    kit = None
    _kit_request = None
    _kit_unread = False
    _kit_rfile = None

    def setup(self):
        super().setup()
        self.wfile = _Counted(self.wfile, self)

    def _kit_put_back(self, data):
        """The server reads ``data`` instead of the bytes that were read already."""
        if self._kit_rfile is None:
            self._kit_rfile = self.rfile
        self.rfile = io.BytesIO(data)

    def parse_request(self):
        if not super().parse_request():
            return False
        try:
            path = urllib.parse.urlsplit(self.path).path
            self._kit_request = Request(self, self.kit.action_of(self.command, path), path in self.kit.quiet)
        except ValueError:  # "//[" and the like
            self.close_connection = True
            self.send_error(400, "The address of the request cannot be read")
            return False
        return self.kit.admit(self, self._kit_request)

    def handle_one_request(self):
        self._kit_request = None
        try:
            super().handle_one_request()
        except GONE:
            if self._kit_request is not None:
                self._kit_request.outcome = "client left"
            raise
        except Exception as error:
            if self._kit_request is not None:
                self._kit_request.outcome = "failed: %s" % type(error).__name__
            raise
        finally:
            request, self._kit_request = self._kit_request, None
            if self._kit_rfile is not None:
                self.rfile, self._kit_rfile = self._kit_rfile, None
            if request is not None:
                self.kit.finished(request)

    def send_response(self, code, message=None):
        if self._kit_request is not None and code >= 200:
            self._kit_request.status = int(code)
        super().send_response(code, message)

    def log_request(self, code="-", size="-"):
        """The kit writes the line, when the answer has ended."""

    def finish(self):
        if self._kit_unread:  # closing with unread bytes resets the connection, and the client loses the answer
            end = time.monotonic() + 2.0
            try:
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                while end > time.monotonic():
                    self.connection.settimeout(max(0.01, end - time.monotonic()))
                    if not self.connection.recv(65536):
                        break
            except OSError:
                pass  # the client is gone
        super().finish()


# ----------------------------------------------------------------------------------------------- server

class ThreadingServer(ThreadingHTTPServer):
    """A thread for every connection.

    Android gives a thread 1 MB of stack, and Python 3.14 does not notice that: input with deep nesting ended the whole
    process instead of raising a RecursionError. The threads get 8 MB, as on Linux.
    """

    request_queue_size = 128  # the default of 5 drops connections when many clients come at once
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        threading.stack_size(8 * 1024 * 1024)
        super().__init__(*args, **kwargs)


class KitHTTPServer(ThreadingServer):
    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], GONE):  # a client that left is in the records
            super().handle_error(request, client_address)


class JsonHandler(BaseHTTPRequestHandler):
    """Base of small servers: JSON in, JSON or bytes out. A subclass has ``get(path)`` and ``post(path, data)``."""

    timeout = 60  # seconds without a byte from the client; otherwise it holds its thread for ever
    MAX_BODY = 32 * 1024 * 1024
    _kit_unread = False

    def log_message(self, format, *args):
        pass  # the kit writes the records

    def send(self, data, status=200, content_type="application/json; charset=utf-8", headers=()):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def error(self, status, text):
        self.send({"error": {"message": text, "code": status}}, status)

    def _refused(self):
        """Pages of other web sites may not use the server of a visitor, neither by request nor by a name that points here."""
        try:
            host = urllib.parse.urlsplit("//" + self.headers.get("Host", "")).hostname or ""
        except ValueError:
            host = ""
        if _from_elsewhere(self.headers) or (self.server.server_address[0] in LOOPBACK and host not in LOOPBACK):
            self.close_connection = self._kit_unread = True
            self.error(403, "Requests of other web sites are refused")
            return True
        return False

    def do_GET(self):
        if not self._refused():
            self.get(urllib.parse.urlsplit(self.path).path)

    def do_POST(self):
        if self._refused():
            return
        length, problem = self.headers.get("Content-Length", ""), None
        if "Transfer-Encoding" in self.headers or not length.isdigit():
            problem = (400, "A valid Content-Length is required")
        elif int(length) > self.MAX_BODY:
            problem = (413, "The limit is %d bytes" % self.MAX_BODY)
        if problem:
            self.close_connection = self._kit_unread = True
            return self.error(*problem)
        try:
            data = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            return self.error(400, "The body must be a JSON object")
        self.post(urllib.parse.urlsplit(self.path).path, data)


def run_server(kit, handler, host, port, title):
    """Runs until Ctrl+C."""
    httpd = KitHTTPServer((host, port), kit.attach(handler))
    port = httpd.server_address[1]
    print("\n".join(["=" * 66, "  " + title] + ["  " + line for line in kit.banner(host, port)] + ["=" * 66, "Press Ctrl+C to stop."]), flush=True)
    try:
        kit.start(host, port)
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nThe server ends.")
    finally:
        httpd.server_close()
        kit.close()
