# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""The calls that the documentation shows, unknown options, and interrupted downloads."""
import ast
import inspect
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from amv_diffusion import cli, core, hub
from amv_diffusion.exceptions import ModelDownloadError

ROOT = Path(__file__).resolve().parents[1]
OTHER_NAMES = {"preset", "sampler", "output_path"}
HELP = "Usage: sd-cli [options]\n  -p, --prompt <text>\n  --rng <name>\n  --tae <file>\n"


def _calls():
    for name in ("README.md", "README.pypi.md", "docs/ADVANCED_PARAMETERS.md"):
        for block in re.findall(r"```python\n(.*?)```", (ROOT / name).read_text(encoding="utf-8"), re.S):
            for node in ast.walk(ast.parse(block)):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "generate":
                    yield name, node


def test_the_documentation_uses_names_that_exist():
    known = set(inspect.signature(core.generate).parameters) | OTHER_NAMES
    calls = list(_calls())
    assert len(calls) > 5
    for name, call in calls:
        given = {word.arg: word.value for word in call.keywords if word.arg}
        assert set(given) <= known, f"{name}, line {call.lineno}: {sorted(set(given) - known)}"
        for key in ("preset", "model"):
            value = getattr(given.get(key), "value", None)
            if isinstance(value, str) and "/" not in value and "." not in value:
                assert value in hub.list_presets(), f"{name}: {key}={value!r}"


@pytest.fixture
def engine(tmp_path):
    """A generate() without download; the engine is a file whose --help answers with HELP."""
    commands, downloads = [], []
    sd_cli = tmp_path / "sd-cli"
    sd_cli.write_text("engine")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"\x00" * 64)

    class Stop(Exception):
        pass

    def start(command, **options):
        commands.append(command)
        raise Stop

    def resolve(name, *args, **kwargs):
        downloads.append(name)
        return model

    def run(help_text=HELP, **arguments):
        answer = subprocess.CompletedProcess([], 0, help_text, "")
        with patch("amv_diffusion.hardware.resolve_device_backend", return_value=("cpu", 0)), \
             patch.object(core, "locate_sd_cli", return_value=sd_cli), \
             patch.object(core, "resolve_model_path", side_effect=resolve), \
             patch.object(core, "check_memory_safety", return_value=(True, "OK")), \
             patch.object(core.subprocess, "run", return_value=answer), \
             patch.object(core.subprocess, "Popen", side_effect=start):
            try:
                core.generate(prompt="a tree", device="cpu", export_gallery=False, **arguments)
            except Stop:
                pass
            except core.TermuxDiffusionError:
                assert commands
        return commands, downloads

    return run


def test_the_names_of_the_command_line_work(engine, tmp_path):
    out = tmp_path / "to.png"
    commands, downloads = engine(preset="sdxs", sampler="lcm", output_path=out, steps=1)
    assert downloads == ["sdxs"]
    command = commands[0]
    assert command[command.index("--sampling-method") + 1] == "lcm"
    assert command[command.index("-o") + 1] == str(out)
    assert not {"--preset", "--sampler", "--output-path"} & set(command)


def test_two_names_with_different_values_are_an_error(engine):
    with pytest.raises(ValueError, match="mean the same argument"):
        engine(preset="sdxs", model="anime")


@pytest.mark.parametrize("arguments, hint", [
    ({"sampling_metod": "lcm"}, "--sampling-method"),
    ({"extra_args": ["--rgn", "cuda"]}, "--rng"),
])
def test_an_unknown_option_ends_before_the_download(engine, arguments, hint):
    with patch.object(core, "resolve_model_path", side_effect=AssertionError("downloaded")):
        with pytest.raises(ValueError, match=f"Unknown option .*did you mean '{hint}'"):
            engine(**arguments)


def test_known_options_and_an_engine_without_help_pass(engine):
    commands, _ = engine(rng="cuda", extra_args=["--tae=x", "-v", "5"])
    assert commands[0][commands[0].index("--rng") + 1] == "cuda"
    commands, _ = engine(help_text="CANNOT LINK EXECUTABLE", something="1")
    assert "--something" in commands[1]


def test_an_interrupted_download_leaves_nothing(tmp_path):
    def stream(url, path, progress):
        path.write_bytes(b"GGUF")
        raise KeyboardInterrupt

    with patch.object(hub, "_stream_download", side_effect=stream), pytest.raises(KeyboardInterrupt):
        hub.download_model("sdxs", cache_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_rests_of_killed_downloads_are_removed(tmp_path):
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait()
    dead = tmp_path / f"a.gguf.{ended.pid}.part"
    running = tmp_path / f"b.gguf.{os.getpid()}.part"
    other = tmp_path / "notes.part"
    for path in (dead, running, other):
        path.write_bytes(b"x")
    del ended  # Windows keeps a process number while a handle is open
    assert hub.clear_cache(cache_dir=tmp_path) == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == sorted([running.name, other.name])


def test_the_command_line_reports_a_failed_or_stopped_download_in_one_line(capsys):
    with patch.object(cli, "download_model", side_effect=ModelDownloadError("no network")):
        assert cli.main(["download", "sdxs"]) == 50
    assert "no network" in capsys.readouterr().err
    with patch.object(cli, "download_model", side_effect=KeyboardInterrupt):
        assert cli.main(["download", "sdxs"]) == 130


def test_the_engine_is_asked_in_the_environment_that_it_runs_in(tmp_path):
    """The CPU engine needs libomp.so; without its library folder it answers "CANNOT LINK EXECUTABLE"."""
    engine = tmp_path / "sd-cli"
    engine.write_text("engine")
    seen = []

    def run(command, env=None, **options):
        works = env and env.get("ENGINE_LIBRARIES") == "cpu"
        seen.append(bool(works))
        return subprocess.CompletedProcess(command, 0 if works else 1, HELP if works else "", "CANNOT LINK EXECUTABLE")

    with patch("amv_diffusion.platform.get_clean_execution_env", side_effect=lambda backend: {"ENGINE_LIBRARIES": backend}), \
         patch.object(core.subprocess, "run", side_effect=run), pytest.raises(ValueError, match="Unknown option"):
        core._refuse_unknown_options(engine, ["--outputpath", "x.png"], "cpu")
    assert seen == [True]
