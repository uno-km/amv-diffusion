# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""There is no prompt cache: nothing may claim one, and --no-cache is accepted without effect."""

import os
import shutil
import tempfile
import pytest
from pathlib import Path
from unittest.mock import patch, MagicMock

from amv_diffusion.core import generate

from amv_diffusion.cli import main


@pytest.mark.parametrize("no_cache", [True, False])
def test_no_prompt_cache_is_claimed_or_written(tmp_path, capsys, no_cache):
    """Earlier versions printed a cache hit for this prompt and stored it as 'verified', without any effect."""
    dummy_output = tmp_path / "out.png"
    dummy_model = tmp_path / "model.gguf"
    dummy_model.write_bytes(b"GGUF" + b"\x00" * 64)

    mock_proc = MagicMock()
    mock_proc.stdout = ["Step 1/1 (100%)\n"]
    mock_proc.returncode = 0

    def fake_wait(timeout=None):
        dummy_output.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        return 0
    mock_proc.wait = fake_wait

    with patch("amv_diffusion.hardware.resolve_device_backend", return_value=("cpu", 0)), \
         patch("amv_diffusion.core.check_memory_safety", return_value=(True, "OK")), \
         patch("amv_diffusion.core.locate_sd_cli", return_value=tmp_path / "sd-cli"), \
         patch("amv_diffusion.core.resolve_model_path", return_value=dummy_model), \
         patch("subprocess.Popen", return_value=mock_proc), \
         patch("amv_diffusion.platform.get_default_cache_dir", return_value=tmp_path):

        res = generate(
            "A cinematic photo of a neon cybernetic tiger walking in Seoul street at night",
            model=str(dummy_model),
            output=dummy_output,
            no_cache=no_cache
        )
    assert res.path.exists()
    assert "cache" not in capsys.readouterr().out.replace(str(tmp_path), "").lower()
    assert not (tmp_path / "prompt_cache").exists()


def test_cli_no_cache_and_non_cache_arguments():
    """Verify CLI parser correctly parses both --no-cache and --non-cache."""
    mock_res = MagicMock()
    mock_res.path.exists.return_value = True

    with patch("amv_diffusion.cli.generate", return_value=mock_res) as mock_gen:
        # Test --no-cache
        main(["generate", "test prompt", "--no-cache"])
        assert mock_gen.call_args.kwargs.get("no_cache") is True

        # Test --non-cache
        main(["generate", "test prompt", "--non-cache"])
        assert mock_gen.call_args.kwargs.get("no_cache") is True

        # Test default (cached)
        main(["generate", "test prompt"])
        assert mock_gen.call_args.kwargs.get("no_cache") is False


def test_z_image_turbo_preset_auto_binding():
    """Verify --preset z-image-turbo automatically binds DiT weights and parameters."""
    mock_res = MagicMock()
    mock_res.path.exists.return_value = True

    with patch("amv_diffusion.cli.generate", return_value=mock_res) as mock_gen:
        main(["generate", "A cyber tiger", "--preset", "z-image-turbo"])
        kwargs = mock_gen.call_args.kwargs
        assert kwargs.get("steps") == 4
        assert kwargs.get("cfg_scale") == 1.0
        assert kwargs.get("sampling_method") == "euler"
        assert "z_image_turbo" in str(kwargs.get("diffusion_model"))
        assert "Qwen3-4B" in str(kwargs.get("llm"))
        assert "z_image_ae" in str(kwargs.get("vae"))
        assert kwargs.get("vae_format") == "flux"


def test_z_image_turbo_with_fast_vae():
    """Verify --preset z-image-turbo with --fast-vae / --taesd activates TAESD and skips heavy VAE."""
    mock_res = MagicMock()
    mock_res.path.exists.return_value = True

    with patch("amv_diffusion.cli.generate", return_value=mock_res) as mock_gen:
        main(["generate", "A cyber tiger", "--preset", "z-image-turbo", "--fast-vae"])
        kwargs = mock_gen.call_args.kwargs
        assert kwargs.get("taesd") == "auto"
        assert kwargs.get("vae") is None  # heavy VAE is skipped when fast-vae is specified

