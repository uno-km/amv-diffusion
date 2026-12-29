# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""The web server is reachable from the network: it must give out generated images only."""
import http.client
import json
import re
import time
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from amv_diffusion import web, workflow
from amv_diffusion._version import __version__
from amv_diffusion.workflow import WorkflowError, WorkflowExecutor, WorkflowFormatError

ROOT = Path(__file__).parent.parent
GRAPH = {"1": {"class_type": "EmptyLatentImage", "inputs": {}}}


@pytest.fixture
def site(tmp_path, monkeypatch):
    home = tmp_path / "home"
    outputs = tmp_path / "gallery"
    flows = tmp_path / "flows" / "user"
    for folder in (home, outputs, flows):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("TERMUX_DIFFUSION_OUTPUT_DIR", str(outputs))
    monkeypatch.setattr(workflow, "get_user_workflows_dir", lambda: flows)
    monkeypatch.chdir(home)
    server = web.DiffusionWebServer(host="127.0.0.1", port=0)
    server.start(blocking=False)
    yield server.server.server_port, home, outputs, flows
    server.stop()


def call(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.read(), response.headers
    finally:
        connection.close()


def test_generated_image_is_served(site):
    port, _, outputs, _ = site
    (outputs / "ai gen_1.png").write_bytes(b"\x89PNG-data")
    status, body, headers = call(port, "GET", "/outputs/ai%20gen_1.png")
    assert (status, body, headers["Content-Type"]) == (200, b"\x89PNG-data", "image/png")


@pytest.mark.parametrize("name", [".git-credentials", "notes.txt", "photo.png"])
def test_home_and_working_directory_are_not_served(site, name):
    port, home, _, _ = site
    (home / name).write_text("SECRET")
    status, body, _ = call(port, "GET", "/outputs/" + name)
    assert status == 404 and b"SECRET" not in body


@pytest.mark.parametrize("path", [
    "../secret.png", "..%2fsecret.png", "..%5csecret.png", "%2e%2e/secret.png", "/secret.png", "", "x.json", "secret.png%00",
])
def test_only_image_names_of_the_output_folder_are_served(site, path):
    port, _, outputs, _ = site
    (outputs.parent / "secret.png").write_text("SECRET")
    (outputs / "x.json").write_text("SECRET")
    status, body, _ = call(port, "GET", "/outputs/" + path)
    assert status == 404 and b"SECRET" not in body


def test_link_out_of_the_output_folder_is_not_followed(site):
    port, home, outputs, _ = site
    (home / "secret").write_text("SECRET")
    try:
        (outputs / "link.png").symlink_to(home / "secret")
    except OSError:
        pytest.skip("this account may not create symbolic links")
    assert call(port, "GET", "/outputs/link.png")[0] == 404


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("wf_id", ["../../secret", "..%2f..%2fsecret", "..", ".hidden"])
def test_workflow_id_cannot_leave_the_folder_when_reading(site, wf_id, suffix):
    port, _, _, flows = site
    (flows.parent.parent / "secret.json").write_text('{"token": "SECRET"}')
    (flows / ".hidden.json").write_text('{"token": "SECRET"}')
    status, body, _ = call(port, "GET", f"/api/workflows/{wf_id}{suffix}")
    assert status == 404 and b"SECRET" not in body


@pytest.mark.parametrize("wf_id", ["../../written", "..\\..\\written", "/written", "C:written", ".written", "a\nb", "x" * 129, 7])
def test_workflow_id_cannot_leave_the_folder_when_saving(site, wf_id):
    port, home, _, _ = site
    before = sorted(p for p in home.parent.rglob("*") if p.is_file())
    body = json.dumps({"workflow": GRAPH, "id": wf_id})
    assert call(port, "POST", "/api/workflow/save", body, {"Content-Type": "application/json"})[0] == 400
    assert sorted(p for p in home.parent.rglob("*") if p.is_file()) == before


@pytest.mark.parametrize("wf_id", ["my_flow", "my flow v1.2", "내_작업"])
def test_plain_workflow_ids_still_work(site, wf_id):
    workflow.save_user_workflow(dict(GRAPH), workflow_id=wf_id)
    assert workflow.get_builtin_workflow(wf_id)["1"]["class_type"] == "EmptyLatentImage"


@pytest.mark.parametrize("origin,expected", [("http://evil.example", 403), ("null", 403), ("same", 200), (None, 200)])
def test_other_sites_cannot_send_commands(site, origin, expected):
    port = site[0]
    headers = {"Content-Type": "text/plain"}
    if origin:
        headers["Origin"] = f"http://127.0.0.1:{port}" if origin == "same" else origin
    assert call(port, "POST", "/api/queue/clear", "{}", headers)[0] == expected


def test_other_sites_cannot_read_answers(site):
    for method, path in (("GET", "/api/queue"), ("OPTIONS", "/api/generate")):
        headers = call(site[0], method, path, headers={"Origin": "http://evil.example"})[2]
        assert not [h for h in headers if h.lower().startswith("access-control-")]


def test_payload_must_be_an_object(site):
    assert call(site[0], "POST", "/api/generate", "[1]")[0] == 400


def test_network_workflow_cannot_name_local_files(site, tmp_path):
    port, home, outputs, _ = site
    flow = home / "flow.json"
    flow.write_text(json.dumps(GRAPH))
    status, body, _ = call(port, "POST", "/api/workflow/inspect", json.dumps({"workflow": str(flow)}))
    assert status == 400 and b"EmptyLatentImage" not in body
    with pytest.raises(WorkflowFormatError):
        WorkflowExecutor().run(str(flow), output_dir=outputs, allow_local_files=False)

    photo = home / "photo.png"
    photo.write_bytes(b"x")
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    graph = {"1": {"class_type": "FaceDetailer", "inputs": {"image": str(photo)}}}
    with pytest.raises(WorkflowError, match="output folder"):
        WorkflowExecutor().run(graph, output_dir=outputs, allow_local_files=False)


def test_canvas_names_the_missing_packages():
    code = ("import sys\nsys.modules['numpy'] = None\nsys.modules['PIL'] = None\nimport amv_diffusion\n"
            "try:\n    amv_diffusion.magic_eraser('a', 'b')\nexcept ImportError as e:\n    print(e)\n")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT)
    assert "amv-diffusion[detailer]" in result.stdout, result.stderr


def test_versions_agree():
    declared = [re.search(pattern, (ROOT / name).read_text(encoding="utf-8")).group(1) for name, pattern in (
        ("pyproject.toml", r'(?m)^version = "(.+)"'), ("setup.py", r'version="(.+?)"'), ("package.json", r'"version": "(.+?)"'))]
    assert set(declared) == {__version__}


@pytest.mark.parametrize("body,length,status", [
    (b"{}", "abc", 400), (b"{}", "-5", 400), (b"", "99999999999", 413),
    (b"\xff\xfe", None, 400), (b"[" * 100000, None, 400), (b'{"n": ' + b"9" * 5000 + b"}", None, 400),
    (b'{"prompt": ["a"]}', None, 400), (b'{"prompt": "a", "model": 5}', None, 400),
])
def test_unusable_bodies_get_an_answer(site, body, length, status):
    connection = http.client.HTTPConnection("127.0.0.1", site[0], timeout=10)
    connection.request("POST", "/api/generate", body, {"Content-Length": length} if length else {})
    assert connection.getresponse().status == status
    connection.close()


def test_a_refused_request_gets_its_answer_although_the_body_was_not_read(site):
    """The body is large and arrives late, so without care the connection is reset before the answer."""
    for _ in range(5):
        with socket.create_connection(("127.0.0.1", site[0]), timeout=10) as client:
            client.sendall(b"POST /api/generate HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: abc\r\n\r\n")
            time.sleep(0.05)
            client.sendall(b"x" * 300000)
            time.sleep(0.05)
            assert b" 400 " in client.recv(100)
