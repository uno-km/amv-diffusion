# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""The command line must send only options that the released engine knows.

An unknown option makes the engine print its usage and stop, so every generation fails.
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from amv_diffusion.cli import main
from amv_diffusion.purger import PurgeSummary

# Options of the released engine sd-cli-cpu (sha256 c9767d22...) that the command line uses without further settings.
ENGINE_OPTIONS = {
    "-p", "-W", "-H", "-t", "-o", "-m", "--steps", "--cfg-scale", "--mmap", "--guidance", "--seed",
    "--offload-to-cpu", "--vae-tiling",
}


class _Started(Exception):
    """Raised in place of starting the engine."""


def _engine_command(options, tmp_path):
    """Run the command line up to the start of the engine and return the engine command and the purge mock."""
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"\x00" * 32)
    commands = []

    def start(cmd, **_):
        if str(cmd[0]) != "sd-cli-cpu":
            raise OSError("only the engine matters here")  # for example the Android wake lock
        commands.append([str(part) for part in cmd])
        raise _Started()

    with patch("amv_diffusion.core.resolve_model_path", return_value=model), \
         patch("amv_diffusion.core.locate_sd_cli", return_value=Path("sd-cli-cpu")), \
         patch("amv_diffusion.core.check_memory_safety", return_value=(True, "OK")), \
         patch("amv_diffusion.purger.purge_idle_processes", return_value=PurgeSummary(threshold_mb=60.0, scanned_count=0)) as purge, \
         patch("amv_diffusion.core.subprocess.Popen", side_effect=start):
        try:
            main(["generate", "a red apple", "--model", str(model), "--steps", "1", "--cfg", "1.0", "--guidance", "3.5",
                  "-o", str(tmp_path / "out.png"), *options])
        except _Started:
            pass
    assert len(commands) == 1
    return commands[0], purge


@pytest.mark.parametrize("own_options", [[], ["--full-accel"], ["--kill", "60"], ["--swap-allowance", "1G", "--safe-budget", "0.8"]])
def test_generate_sends_only_engine_options(own_options, tmp_path):
    command, purge = _engine_command(own_options, tmp_path)
    assert purge.called is ("--kill" in own_options)
    options = {part for part in command[1:] if part.startswith("-")}
    assert options - ENGINE_OPTIONS == set()


def _seed(options, tmp_path):
    command, _ = _engine_command(options, tmp_path)
    return int(command[command.index("--seed") + 1])


def test_given_seed_reaches_the_engine(tmp_path):
    assert _seed(["--seed", "0"], tmp_path) == 0
    assert _seed(["--seed", "42"], tmp_path) == 42


@pytest.mark.parametrize("options", [[], ["--seed", "-1"]])
def test_every_generation_without_a_seed_gets_another_one(options, tmp_path):
    seeds = [_seed(options, tmp_path) for _ in range(3)]
    assert len(set(seeds)) == 3
    assert all(0 <= seed < 2**32 for seed in seeds)
