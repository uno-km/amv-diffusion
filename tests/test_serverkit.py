"""The shared server kit: who may connect, what is recorded, connectors."""

import argparse
import http.client
import importlib
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

PACKAGE = next(p.parent.name for p in Path(__file__).resolve().parents[1].glob("amv_*/_serverkit.py"))
kit_module = importlib.import_module(PACKAGE + "._serverkit")
KitHTTPServer = kit_module.KitHTTPServer
ServerKit, ServerOptionError, ServerOptions = kit_module.ServerKit, kit_module.ServerOptionError, kit_module.ServerOptions


class Echo(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.reply({"path": self.path, "auth": self.headers.get("Authorization"), "cookie": self.headers.get("Cookie")})

    def do_POST(self):
        self.reply({"body": self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")})

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def serve(tmp_path):
    running = []

    def start(handler=Echo, actions=None, quiet=(), open_paths=(), **options):
        options.setdefault("log_dir", str(tmp_path / "logs"))
        kit = ServerKit("amv-test", ServerOptions(**options), actions, quiet, open_paths)
        httpd = KitHTTPServer(("127.0.0.1", 0), kit.attach(handler))
        kit.start("127.0.0.1", httpd.server_address[1])
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        running.append((httpd, kit))
        kit.test_port = httpd.server_address[1]
        return kit
    yield start
    for httpd, kit in running:
        httpd.shutdown()
        httpd.server_close()
        kit.close()


def ask(kit, method="GET", path="/", body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", kit.test_port, timeout=10)
    c.request(method, path, body, headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data, r


def records(folder, wanted=1, event="request"):
    for _ in range(100):  # the record follows the answer
        lines = [json.loads(line) for f in Path(folder).glob("access-*.jsonl") for line in f.read_text(encoding="utf-8").splitlines()]
        found = [r for r in lines if r["event"] == event]
        if len(found) >= wanted:
            return found
        time.sleep(0.02)
    raise AssertionError("only %r" % lines)


def test_request_is_shown_and_recorded(serve, tmp_path, capsys):
    kit = serve(actions={("POST", "/make"): "make a picture"})
    assert ask(kit, "POST", "/make?a=1", b"{}", {"User-Agent": "Mozilla/5.0 (Linux; Android 15) Chrome/140 Mobile Safari"})[0] == 200
    record = records(tmp_path / "logs")[0]
    assert (record["client"], record["action"], record["status"], record["path"], record["received"]) == ("127.0.0.1", "make a picture", 200, "/make?a=1", 2)
    assert record["sent"] > 0 and "content" not in record
    out = capsys.readouterr().out
    assert "new client 127.0.0.1 (Chrome on Android)" in out and "make a picture" in out


def test_status_polls_are_only_in_the_full_log(serve, tmp_path, capsys):
    kit = serve(quiet=["/poll"])
    ask(kit, path="/poll")
    ask(kit, path="/seen")
    assert [r["path"] for r in records(tmp_path / "logs")] == ["/seen"]
    assert "/poll" not in capsys.readouterr().out
    full = serve(quiet=["/poll"], access_log="full", log_dir=str(tmp_path / "full"))
    ask(full, path="/poll")
    assert records(tmp_path / "full")[0]["path"] == "/poll"


def test_readiness_polls_before_the_start_leave_no_record(serve, tmp_path, capsys):
    kit = serve(quiet=["/poll"], access_log="full")
    kit.running = False  # as while a model loads
    ask(kit, path="/poll")
    time.sleep(0.2)
    kit.running = True
    assert "client" not in capsys.readouterr().out and not kit.clients
    ask(kit, path="/poll")
    assert [r["path"] for r in records(tmp_path / "logs")] == ["/poll"]


def test_text_of_requests_only_when_asked_for(serve, tmp_path):
    chat = json.dumps({"messages": [{"role": "user", "content": "first"}, {"role": "user", "content": "the secret question"}]}).encode()
    ask(serve(), "POST", "/chat", chat)
    assert "secret" not in json.dumps(records(tmp_path / "logs"))
    kit = serve(log_content="on", log_dir=str(tmp_path / "content"))
    status, data, _ = ask(kit, "POST", "/chat", chat)
    assert json.loads(data)["body"].encode() == chat  # the server still gets the whole body
    assert records(tmp_path / "content")[0]["content"] == "the secret question"


def test_terminal_gets_no_control_characters(serve, capsys):
    kit = serve()
    with socket.create_connection(("127.0.0.1", kit.test_port)) as s:
        s.sendall(b"GET /a\x1b[2Jb HTTP/1.1\r\nHost: x\r\nUser-Agent: \x1b]0;evil\x07\r\nConnection: close\r\n\r\n")
        while s.recv(4096):
            pass
    time.sleep(0.1)
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\\x1b[2Jb" in out


def test_key(serve, tmp_path, capsys):
    kit = serve(api_key="right-key", open_paths=["/health"])
    assert ask(kit)[0] == 401
    assert ask(kit, path="/health")[0] == 200
    assert ask(kit, headers={"Authorization": "Bearer wrong"})[0] == 401
    assert ask(kit, headers={"Authorization": "Bearer right-key"})[0] == 200
    assert ask(kit, headers={"X-API-Key": "right-key"})[0] == 200
    status, page, _ = ask(kit, headers={"Accept": "text/html"})
    assert status == 401 and b"<form" in page
    status, _, r = ask(kit, path="/page?key=right-key&b=2")
    assert (status, r.headers["Location"]) == (303, "/page?b=2")
    cookie = r.headers["Set-Cookie"].split(";")[0]
    assert "right-key" not in cookie and "HttpOnly" in r.headers["Set-Cookie"]
    assert ask(kit, headers={"Cookie": cookie})[0] == 200
    status, _, r = ask(kit, "POST", "/_amv/login", b"key=right-key", {"Content-Type": "application/x-www-form-urlencoded"})
    assert (status, r.headers["Location"]) == (303, "/")
    assert ask(kit, path="//elsewhere.example/?key=right-key")[2].headers["Location"].startswith("/") and not \
        ask(kit, path="//elsewhere.example/?key=right-key")[2].headers["Location"].startswith("//")
    records(tmp_path / "logs", 3)
    written = "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "logs").iterdir()) + capsys.readouterr().out
    assert "right-key" not in written


def test_guessing_keys_is_slowed_down(serve):
    kit = serve(api_key="right-key")
    codes = [ask(kit, headers={"Authorization": "Bearer %d" % i})[0] for i in range(12)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429] * 2


def test_addresses(serve, tmp_path):
    assert ask(serve(block=["127.0.0.0/8"]))[0] == 403
    assert "blocked" in records(tmp_path / "logs", event="refused")[0]["outcome"]
    assert ask(serve(allow=["192.168.0.0/24"]))[0] == 200  # this device always may
    kit = serve(allow=["192.168.0.0/24"])

    class Far:
        client, quiet = "10.0.0.5", False
    assert kit._refusal(Far)[0] == 403
    Far.client = "192.168.0.7"
    assert kit._refusal(Far) is None


def test_rate_limit(serve):
    kit = serve(rate_limit=3, quiet=["/poll"])
    assert [ask(kit)[0] for _ in range(5)] == [200, 200, 200, 429, 429]
    assert ask(kit, path="/poll")[0] == 200


def test_refused_upload_still_gets_its_answer(serve):
    kit = serve(api_key="k")
    status, data, _ = ask(kit, "POST", "/x", b"x" * 3_000_000)
    assert status == 401 and b"key" in data


def test_connector(serve, tmp_path, capsys):
    file = tmp_path / "mine.py"
    file.write_text('''
def setup(app):
    @app.route("GET", "/hello")
    def hello(request):
        return {"hello": request.query.get("name"), "from": request.client}

    @app.on_request
    def check(request):
        if request.path == "/closed":
            return app.reply({"error": "closed"}, 418)
        if request.path == "/broken":
            raise RuntimeError("bug")
        if request.path == "/change":
            request.json = {"changed": request.json["n"] + 1}

    @app.on_finish
    def done(record):
        app.log("DONE %s %s" % (record["path"], record["status"]))

    app.on_start(lambda: app.log("STARTED " + app.name))
    app.on_stop(lambda: app.log("STOPPED"))
''', encoding="utf-8")
    kit = serve(connector=[str(file)])
    assert json.loads(ask(kit, path="/hello?name=x")[1]) == {"hello": "x", "from": "127.0.0.1"}
    assert ask(kit, path="/hello", headers={"Origin": "http://evil.example"})[0] == 403
    assert ask(kit, path="/closed")[0] == 418
    assert ask(kit, path="/broken")[0] == 500  # a check that fails lets nothing through
    assert json.loads(json.loads(ask(kit, "POST", "/change", b'{"n": 1}')[1])["body"]) == {"changed": 2}
    assert ask(kit, path="/other")[0] == 200
    records(tmp_path / "logs", 5)
    kit.close()
    out = capsys.readouterr().out
    assert "STARTED amv-test" in out and "DONE /closed 418" in out and "STOPPED" in out and "1 client in this run" in out


@pytest.mark.parametrize("text", ["def setup(app):\n    raise RuntimeError('x')\n", "x = 1\n", "not python"])
def test_unusable_connector_stops_the_start(tmp_path, text):
    file = tmp_path / "bad.py"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(ServerOptionError):
        ServerKit("amv-test", ServerOptions(connector=[str(file)], log_dir="none"))
    with pytest.raises(ServerOptionError):
        ServerKit("amv-test", ServerOptions(connector=[str(tmp_path / "missing.py")], log_dir="none"))


def test_webhook(serve):
    got = []

    class Sink(Echo):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.reply({})
    sink = KitHTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=sink.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    kit = serve(webhook="http://127.0.0.1:%d/in" % sink.server_address[1], webhook_events="request")
    ask(kit, path="/a")
    for _ in range(200):  # the record leaves after the answer
        if got:
            break
        time.sleep(0.05)
    kit.close()
    sink.shutdown()
    sink.server_close()
    assert [(r["event"], r["path"], r["server"]) for r in got] == [("request", "/a", "amv-test")]


def test_dead_webhook_does_not_hold_up_answers(serve, capsys):
    kit = serve(webhook="http://127.0.0.1:1/")
    started = time.monotonic()
    assert ask(kit)[0] == 200 and time.monotonic() - started < 2
    kit.close()
    assert "webhook does not take" in capsys.readouterr().err


def test_old_record_files_go_and_other_files_stay(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    for name in ("access-2020-01-01.jsonl", "notes-2020-01-01.jsonl", "access-2020-01-01.jsonl.bak"):
        (folder / name).write_text("x")
    ServerKit("amv-test", ServerOptions(log_dir=str(folder), log_days=0))
    assert (folder / "access-2020-01-01.jsonl").exists()
    ServerKit("amv-test", ServerOptions(log_dir=str(folder), log_days=3))
    assert sorted(p.name for p in folder.iterdir() if "2020" in p.name) == ["access-2020-01-01.jsonl.bak", "notes-2020-01-01.jsonl"]


def test_record_file_has_a_limit(tmp_path, capsys):
    files = kit_module._RecordFiles(tmp_path / "small", 0, 1)
    files.limit = 100
    assert files.write({"a": "x" * 50}) is None
    assert "full" in files.write({"a": "x" * 50})
    assert files.write({"a": "x" * 50}) is None
    files.close()


@pytest.mark.parametrize("options", [{"allow": ["nonsense"]}, {"rate_limit": -1}, {"access_log": "loud"}, {"api_key": "a b"},
                                     {"webhook": "file:///etc/passwd"}, {"webhook_events": "x"}, {"speed": 1}])
def test_unusable_options(options):
    with pytest.raises(ServerOptionError):
        ServerOptions(**options)


def parsed(*argv):
    parser = argparse.ArgumentParser()
    kit_module.add_server_options(parser)
    return ServerOptions.from_args("amv-test", parser.parse_args(argv))


def test_network_switch_and_saved_settings(tmp_path):
    assert parsed().host() == "127.0.0.1"
    assert parsed("--network").host() == "0.0.0.0"
    first = parsed("--network", "on", "--api-key", "auto", "--allow", "192.168.0.0/24", "--save-settings")
    file = kit_module.settings_path("amv-test")
    assert file.is_file()
    if kit_module.os.name == "posix":
        assert file.stat().st_mode & 0o077 == 0
    again = parsed()
    assert (again.host(), again.api_key, again.allow) == ("0.0.0.0", first.api_key, ["192.168.0.0/24"])
    assert parsed("--network", "off").host() == "127.0.0.1"  # the command line wins
    assert parsed("--api-key", "none").api_key == ""
    assert parsed("--no-settings").host() == "127.0.0.1"
    file.write_text('{"network": "maybe"}')
    with pytest.raises(ServerOptionError):
        parsed()


def test_options_for_a_server_in_the_background(monkeypatch):
    first = ServerOptions(network="on", api_key="auto", allow=["10.0.0.0/8"])
    monkeypatch.setenv(kit_module.HANDED_ON, first.environment()[kit_module.HANDED_ON])
    second = parsed()
    assert (second.host(), second.api_key, second.allow, second.key_was_made) == ("0.0.0.0", first.api_key, ["10.0.0.0/8"], False)
    assert kit_module.HANDED_ON not in kit_module.os.environ  # programs that the server starts do not see the key


def test_action_names():
    kit = ServerKit("amv-test", ServerOptions(log_dir="none"), {("GET", "/"): "open the page", ("GET", "/out/*"): "see a picture"})
    assert [kit.action_of("GET", p) for p in ("/", "/out/a.png", "/other")] == ["open the page", "see a picture", ""]


def test_banner_says_who_can_connect(tmp_path):
    def text(host="0.0.0.0", **options):
        return "\n".join(ServerKit("amv-test", ServerOptions(log_dir="none", **options)).banner(host, 1234))
    assert "off (this device only" in text("127.0.0.1")
    assert "NONE. Everyone" in text()
    assert "NONE" not in text(api_key="abc") and "abc" not in text(api_key="abc")
    assert "?key=" in text(api_key="auto")


def test_many_clients_at_once(serve, tmp_path):
    kit = serve(access_log="off")
    codes = []

    def client():
        for _ in range(10):
            codes.append(ask(kit)[0])
    threads = [threading.Thread(target=client) for _ in range(20)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert codes == [200] * 200
    assert len(records(tmp_path / "logs", 200)) == 200


def test_deep_nesting_does_not_end_the_process(serve, tmp_path):
    class Deep(kit_module.JsonHandler):
        def post(self, path, data):
            self.send({"ok": True})

    kit = serve(handler=Deep, log_content="on")
    for body in (b"[" * 200000, b'{"a":' * 200000):
        assert ask(kit, "POST", "/", body)[0] == 400
    assert ask(kit, "POST", "/", b'{"prompt": "x"}')[0] == 200
    assert len(records(tmp_path / "logs", 3)) == 3
