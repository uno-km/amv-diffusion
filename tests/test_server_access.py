"""The options of --network, --api-key and so on reach the real server of this package."""

import http.client
import json
import threading

import pytest

from amv_diffusion._serverkit import ServerOptions
from amv_diffusion.web import DiffusionWebServer


@pytest.fixture
def server(tmp_path):
    server = DiffusionWebServer(port=0, options=ServerOptions(api_key="secret", log_dir=str(tmp_path)))
    server.start(blocking=False)
    yield server.server.server_address[1]
    server.stop()


def ask(port, method, path, body=None, **headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def test_key_page_and_records(server, tmp_path, capsys):
    assert ask(server, "GET", "/api/status")[0] == 401
    assert ask(server, "POST", "/api/queue/clear", b"{}")[0] == 401
    status, page = ask(server, "GET", "/", X_API_Key="secret")
    assert status == 200 and len(page) > 10000
    assert ask(server, "POST", "/api/queue/clear", b"{}", X_API_Key="secret")[0] == 200
    assert ask(server, "POST", "/api/queue/clear", b"{}", X_API_Key="secret", Origin="http://evil.example")[0] == 403
    threading.Event().wait(0.2)
    records = [json.loads(line) for line in next(tmp_path.glob("access-*.jsonl")).read_text(encoding="utf-8").splitlines()]
    assert [r["action"] for r in records if r.get("status") == 200] == ["open the page", "clear the queue"]
    assert "clear the queue" in capsys.readouterr().out
