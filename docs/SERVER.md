# amv-diffusion: access, records and connectors

`amv-diffusion web` opens the studio page and its API at port 11553. By default only this device can connect. Everything below is off until you ask for it, except the records on this device.

```bash
amv-diffusion web                                  # this device only
amv-diffusion web --network --api-key auto         # other devices too, with a key that is made and shown at the start
amv-diffusion web --network --api-key auto --save-settings   # the same at every start from now on
amv-diffusion web --network off                    # only this device again (once)
amv-diffusion web --no-settings                    # without the saved options (once)
```

## Who may connect

| Option | Meaning [default] |
| :--- | :--- |
| `--network on\|off` | `on`: other devices of the network can connect [off] |
| `--api-key KEY` | Every client needs this key. `auto` makes one, `none` asks for none [none] |
| `--allow ADDRESS` | Only these addresses, for example `192.168.0.12` or `192.168.0.0/24` (repeatable). This device always may |
| `--block ADDRESS` | Never these addresses (repeatable) |
| `--rate-limit N` | At most N requests a minute per client; status polls do not count [0: no limit] |

Programs send the key as `Authorization: Bearer KEY` or `X-API-Key: KEY`. A browser opens `http://ADDRESS:PORT/?key=KEY`, or types the key into the page that appears; a cookie keeps it for this run of the server. After 10 wrong keys a client waits a minute. The connection is not encrypted (HTTP): use the network option in networks that you trust, or through a VPN such as Tailscale. Without `--api-key`, `--network` lets everyone in the network use the server.

## What they did

The terminal shows every new client and one line per request:

```text
21:10:33  + new client 192.168.0.12 (Chrome on Android)
21:10:35  192.168.0.12     make a picture  POST /api/generate  200  0.2 s
21:10:41  192.168.0.40     -  GET /  401  0.0 s  [refused: A key is needed]
```

After Ctrl+C there is a summary of the clients. The same records go into one file per day, one JSON object per line: `~/.amv/logs/amv-diffusion/access-2026-12-30.jsonl`.

| Option | Meaning [default] |
| :--- | :--- |
| `--access-log off\|short\|full` | Terminal: `full` adds sizes, the program of the client, and the status polls of pages [short] |
| `--log-dir FOLDER` | Another folder; `none` writes no file [`~/.amv/logs/amv-diffusion`] |
| `--log-days N` | Delete record files after N days; 0 keeps them [14] |
| `--log-max-mb N` | Largest file of one day [50] |
| `--log-content on\|off` | Also record the text of the request (prompt, last chat message, up to 2000 characters) [off] |

The records hold the addresses of the people who connect, and with `--log-content` what they write. Tell them.

## Connectors

A connector is a Python file with a function `setup(app)`. It can add addresses, check or change requests, and do something after every answer:

```python
# my_connector.py        amv-diffusion web --connector my_connector.py
def setup(app):
    @app.route("GET", "/hello")              # a new address
    def hello(request):
        return {"hello": request.client}     # dict or list: JSON; text; bytes; app.reply(body, status, content_type, headers)

    @app.on_request                          # before the server sees the request
    def office_hours(request):
        import time
        if not 8 <= time.localtime().tm_hour < 22:
            return app.reply({"error": "closed"}, 503)   # returning nothing lets it pass

    @app.on_finish                           # after the answer
    def tell(record):
        if record["action"] == "make a picture":
            app.log("%s used it for %s s" % (record["client"], record["seconds"]))
```

`request` has `client`, `method`, `path`, `query`, `headers`, `agent`, `action`, `body` (bytes) and `json`; `body` and `json` can be set to change the request. `app.on_start` and `app.on_stop` take functions without arguments. A connector that cannot be loaded stops the start, and a check that fails answers 500: neither lets a request through unchecked. A connector is a program with your rights; use only files that you trust.

Without any code, `--webhook URL` sends every record as JSON to an address of yours (`--webhook-events start,stop,client,request,refused` chooses which). If the receiver is slow or away, answers are not held up; lost records are counted in the terminal.

## Saved options

`--save-settings` keeps the options above in `~/.config/amv/amv-diffusion-server.json` (readable only by you; it can hold the key). Options of the command line win over the file.
