# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""Failures and unknown values must be reported as such (3.0.5).

The engine is simulated: a small Python script or a mock takes the place of sd-cli.
"""
import json
import logging
import re
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import amv_diffusion
from amv_diffusion import canvas, cli, core, hardware, hub, installer, selftest, web
from amv_diffusion.core import GenerationResult, generate
from amv_diffusion.exceptions import ModelNotFoundError, PlatformNotSupportedError, TermuxDiffusionError
from amv_diffusion.workflow import WorkflowError, WorkflowExecutor

ROOT = Path(__file__).resolve().parent.parent
PNG = b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR" + (320).to_bytes(4, "big") + (200).to_bytes(4, "big") + b"\x00" * 9

# Shortened output of the released engine for an unknown option.
USAGE = ["error: unknown argument: --x", "Usage: sd-cli [options]", "Options:"] + [f"  --option-{i}   text {i}" for i in range(40)]


class Engine:
    """Stands in for subprocess.Popen: records every command and plays back prepared runs."""

    def __init__(self, *runs):
        self.runs = list(runs)  # (return code, output lines)
        self.commands = []

    def __call__(self, cmd, **_):
        if "-o" not in cmd:
            raise OSError("only the engine matters here")
        self.commands.append([str(part) for part in cmd])
        code, lines = self.runs.pop(0)
        if code == 0:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(PNG)
        process = MagicMock(stdout=[line + "\n" for line in lines], returncode=code)
        process.poll.return_value = code
        return process


@pytest.fixture
def run(tmp_path, monkeypatch):
    """generate() with a simulated engine: run(engine, backend='cpu', **arguments)."""
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"\x00" * 32)
    monkeypatch.setenv("TERMUX_DIFFUSION_CACHE", str(tmp_path / "cache"))

    def start(engine, backend="cpu", **arguments):
        def resolve(device):
            return ("cpu", 0) if device == "cpu" else (backend, 99 if backend != "cpu" else 0)

        values = dict(prompt="a red apple", model=str(model), output=tmp_path / "out.png", export_gallery=False, wake_lock=False)
        values.update(arguments)
        with patch("amv_diffusion.hardware.resolve_device_backend", side_effect=resolve), \
             patch("amv_diffusion.core.locate_sd_cli", side_effect=lambda device: Path(f"sd-cli-{device}")), \
             patch("amv_diffusion.core.check_memory_safety", return_value=(True, "OK")), \
             patch("amv_diffusion.selftest.run_binary_self_test", return_value=selftest.SelfTestResult(stage1_load_passed=True)), \
             patch("amv_diffusion.core.subprocess.Popen", side_effect=engine):
            return generate(**values)

    return start


# --- the engine's own error (11)

def test_engine_error_line_is_in_the_exception(run):
    with pytest.raises(TermuxDiffusionError) as info:
        run(Engine((1, USAGE)))
    first_line = str(info.value).splitlines()[0]
    assert "Engine process failed with return code 1" in first_line
    assert "error: unknown argument: --x" in first_line


def test_engine_error_line_is_in_the_cli_output(tmp_path, capsys):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"\x00" * 32)
    with patch("amv_diffusion.core.locate_sd_cli", return_value=Path("sd-cli-cpu")), \
         patch("amv_diffusion.core.subprocess.Popen", side_effect=Engine((1, USAGE))):
        code = cli.main(["generate", "a red apple", "--model", str(model), "-o", str(tmp_path / "out.png"), "--x"])
    assert code != 0
    assert "error: unknown argument: --x" in capsys.readouterr().err


def test_missing_image_is_not_announced_as_generated(run, capsys):
    engine = Engine((0, ["[ERROR] stable-diffusion.cpp:1 - out of memory"]))
    with patch.object(Path, "write_bytes"), pytest.raises(TermuxDiffusionError, match="out of memory"):
        run(engine)
    assert "Artifact generated" not in capsys.readouterr().out


# --- second attempt on the CPU (2)

def test_cpu_attempt_keeps_every_argument_and_warns(run, caplog, tmp_path):
    lora = tmp_path / "lora"
    lora.mkdir()
    engine = Engine((1, ["ggml_vulkan: device lost", "error: vk::DeviceLostError"]), (0, ["sampling completed"]))
    with caplog.at_level(logging.WARNING):
        result = run(
            engine, backend="vulkan", device="auto", seed=7, guidance=3.5, flow_shift=2.0, vae_format="flux", clip_on_cpu=True,
            diffusion_fa=True, mmap=False, lora_dir=lora, extra_args=["--extra", "5"], params_backend="diffusion=cpu", rng="cuda",
        )
    first, second = engine.commands
    assert (first[0], second[0]) == ("sd-cli-vulkan", "sd-cli-cpu")
    for option in ("--guidance", "--flow-shift", "--vae-format", "--seed", "--lora-model-dir", "--extra", "--params-backend", "--rng"):
        assert first[first.index(option) + 1] == second[second.index(option) + 1], option
    assert "--clip-on-cpu" in second and "--diffusion-fa" in second and "--mmap" not in second
    assert result.device == "cpu"
    assert len(result.warnings) == 1
    assert "vulkan" in result.warnings[0] and "CPU" in result.warnings[0] and "DeviceLostError" in result.warnings[0]
    assert result.warnings[0] in caplog.text


@pytest.mark.parametrize("arguments", [{"device": "vulkan"}, {"device": "gpu"}, {"device": "auto", "strict_vulkan": True}])
def test_requested_gpu_never_becomes_cpu(run, arguments):
    engine = Engine((1, ["error: vk::DeviceLostError"]), (0, []))
    with patch.dict(sys.modules, {"ameva_runtime": MagicMock()}), \
         patch("amv_diffusion.core._describe_engine_failure", wraps=getattr(core, "_describe_engine_failure", None), create=True), \
         pytest.raises(TermuxDiffusionError):
        run(engine, backend="vulkan", **arguments)
    assert len(engine.commands) <= 1


@pytest.mark.parametrize("device", ["auto", "cpu"])
def test_strict_vulkan_does_not_start_on_the_cpu(run, device):
    engine = Engine((0, []))
    with pytest.raises(PlatformNotSupportedError, match="strict_vulkan"):
        run(engine, backend="cpu", device=device, strict_vulkan=True)
    assert engine.commands == []


# --- Z-Image files (3)

@pytest.fixture
def empty_cache(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    monkeypatch.setenv("TERMUX_DIFFUSION_CACHE", str(cache))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(hub, "_active_cache_dir", None)
    urls = []

    def download(url, target, _callback):
        urls.append(url)
        Path(target).write_bytes(b"GGUF" + b"\x00" * 32)

    monkeypatch.setattr(hub, "_stream_download", download)
    return urls


Z_MODEL = "https://huggingface.co/leejet/Z-Image-Turbo-GGUF/resolve/main/z_image_turbo-Q2_K.gguf"
Z_LLM = "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q2_K.gguf"
Z_VAE = "https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors"
Z_TAESD = "https://huggingface.co/madebyollin/taef1/resolve/main/diffusion_pytorch_model.safetensors"


@pytest.mark.parametrize("name", ["z-image-turbo", "z-image", "turbo-6b"])
def test_z_image_downloads_missing_files(run, empty_cache, name):
    engine = Engine((0, []))
    run(engine, model=name)
    assert sorted(empty_cache) == sorted([Z_MODEL, Z_LLM, Z_VAE])
    command = engine.commands[0]
    assert Path(command[command.index("--diffusion-model") + 1]).is_file()
    assert Path(command[command.index("--vae") + 1]).is_file()


@pytest.mark.parametrize("options, decoder", [([], Z_VAE), (["--fast-vae"], Z_TAESD)])
def test_z_image_preset_of_the_cli_downloads_missing_files(empty_cache, tmp_path, options, decoder):
    engine = Engine((0, []))
    with patch("amv_diffusion.hardware.resolve_device_backend", return_value=("cpu", 0)), \
         patch("amv_diffusion.core.locate_sd_cli", return_value=Path("sd-cli-cpu")), \
         patch("amv_diffusion.core.subprocess.Popen", side_effect=engine), \
         patch("amv_diffusion.selftest.run_binary_self_test", return_value=selftest.SelfTestResult(stage1_load_passed=True)), \
         patch.dict(sys.modules, {"ameva_runtime": MagicMock(), "ameva_runtime.vulkan": MagicMock(), "ameva_runtime.vulkan.adapters": MagicMock(
             DiffusionAdapter=MagicMock(get_execution_env=lambda env: env))}):
        code = cli.main(["generate", "a red apple", "--preset", "z-image-turbo", "-o", str(tmp_path / "out.png"), *options])
    assert code == 0
    assert sorted(empty_cache) == sorted([Z_MODEL, Z_LLM, decoder])


def test_cached_z_image_files_are_not_downloaded_again(run, empty_cache, tmp_path):
    models = tmp_path / "cache" / "models"
    models.mkdir(parents=True)
    for name in ("z_image_turbo-Q2_K.gguf", "Qwen3-4B-Instruct-2507-Q2_K.gguf", "taef1.safetensors"):
        (models / name).write_bytes(b"GGUF" + b"\x00" * 32)
    engine = Engine((0, []))
    run(engine, model="z-image-turbo")
    assert empty_cache == []
    assert "--taesd" in engine.commands[0]


def test_the_small_decoder_of_flux_is_not_used_for_sd_models(empty_cache, tmp_path):
    from amv_diffusion.core import _resolve_taesd_path
    models = Path(hub.get_default_cache_dir()) / "models"
    models.mkdir(parents=True, exist_ok=True)
    (models / "taef1.safetensors").write_bytes(b"x")
    assert _resolve_taesd_path("auto", flux_latents=True).name == "taef1.safetensors"
    with pytest.raises(FileNotFoundError, match="taesd.safetensors"):
        _resolve_taesd_path("auto", flux_latents=False)
    (models / "taesd.safetensors").write_bytes(b"x")
    assert _resolve_taesd_path("auto", flux_latents=False).name == "taesd.safetensors"


def test_unknown_file_names_are_still_an_error(empty_cache):
    for name in ("my-model.gguf", "diffusion_pytorch_model.safetensors"):
        with pytest.raises(ModelNotFoundError):
            hub.resolve_model_path(name)
    assert empty_cache == []


# --- unknown values (7, 8)

def test_unknown_model_size_is_none(empty_cache):
    assert core.get_model_file_size("no-such-model.gguf") is None
    assert core.get_model_file_size("sdxs") is None  # known, but not on this device
    assert core.get_model_file_size(None) == 0
    assert empty_cache == []


def test_memory_policy_with_unknown_size_uses_the_careful_settings():
    with patch("amv_diffusion.core.get_kernel_physical_memory_gb", return_value=(24.0, 20.0)):
        limit, stream, reason = core.resolve_vram_and_streaming_policy(None, False, model_bytes=None)
    assert (limit, stream) == ("vulkan0=1", True)
    assert "unknown" in reason


def test_metrics_that_cannot_be_measured_are_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.delattr(hardware.os, "getloadavg", raising=False)
    with patch.object(hardware.Path, "exists", return_value=False), \
         patch.object(hardware.Path, "is_file", return_value=False), \
         patch("builtins.open", side_effect=FileNotFoundError("/proc")):
        metrics = hardware.get_system_resource_metrics()
    assert set(metrics.values()) == {None}


def test_canvas_profile_without_memory_measurement():
    with patch.object(canvas, "_get_process_rss_mb", return_value=None):
        from PIL import Image
        _, _, profile = canvas.magic_expand(Image.new("RGB", (32, 32)), target_width=48, target_height=32)
    assert profile.peak_rss_mb is None and profile.rss_delta_mb is None
    assert "not measured" in profile.summary()


def test_old_image_has_no_invented_metadata(tmp_path):
    (tmp_path / "old.png").write_bytes(PNG)
    with patch.object(web, "_output_dirs", return_value=[tmp_path]):
        result = web._get_latest_existing_result()
    assert (result["filename"], result["url"]) == ("old.png", "/outputs/old.png")
    assert (result["width"], result["height"]) == (320, 200)
    assert {result[key] for key in ("elapsed_sec", "device", "steps", "seed")} == {None}


# --- workflow values (6)

def _sampler_workflow(class_type="KSampler", latent=None, sampler=None, shift=None):
    nodes = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sdxs"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a red apple"}},
        "3": {"class_type": "EmptyLatentImage", "inputs": {"width": 256, "height": 256, "batch_size": 1, **(latent or {})}},
        "5": {"class_type": class_type, "inputs": {"model": ["1", 0], "positive": ["2", 0], "latent_image": ["3", 0], **(sampler or {})}},
    }
    if shift is not None:
        nodes["4"] = {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": shift}}
    return nodes


def _run_workflow(workflow, tmp_path):
    calls = []

    def fake(**arguments):
        calls.append(arguments)
        Path(arguments["output"]).write_bytes(PNG)
        return _result(Path(arguments["output"]))

    with patch("amv_diffusion.core.generate", side_effect=fake):
        outcome = WorkflowExecutor().run(workflow, output_dir=tmp_path, progress=False)
    return outcome, calls


def _result(path, **values):
    return GenerationResult(
        path=path, gallery_path=None, prompt="", negative_prompt=None, model="sdxs", device="cpu", steps=1, cfg_scale=1.0,
        width=256, height=256, seed=1, elapsed_sec=1.0, **values,
    )


@pytest.mark.parametrize("change, node, field, value", [
    ({"latent": {"width": "wide"}}, "3", "width", "wide"),
    ({"latent": {"height": 512.5}}, "3", "height", 512.5),
    ({"latent": {"batch_size": []}}, "3", "batch_size", []),
    ({"shift": "strong"}, "4", "shift", "strong"),
    ({"sampler": {"steps": "many"}}, "5", "steps", "many"),
    ({"sampler": {"cfg": "nan"}}, "5", "cfg", "nan"),
    ({"sampler": {"seed": True}}, "5", "seed", True),
])
def test_bad_workflow_value_is_an_error(tmp_path, change, node, field, value):
    with pytest.raises(WorkflowError) as info:
        _run_workflow(_sampler_workflow(**change), tmp_path)
    text = str(info.value)
    assert f"Node {node}:" in text and f"'{field}'" in text and repr(value) in text


def _ui_sampler(class_type, widgets):
    return {"nodes": [{"id": 5, "type": class_type, "inputs": [], "outputs": [], "widgets_values": widgets}], "links": []}


def test_bad_sampler_widget_is_an_error(tmp_path):
    with pytest.raises(WorkflowError, match="Node 5: KSampler.*'cfg'.*'high'"):
        _run_workflow(_ui_sampler("KSampler", [1, "fixed", 4, "high", "euler", "karras", 1.0]), tmp_path)


def test_bad_detailer_value_and_ratio_are_errors(tmp_path):
    (tmp_path / "a.png").write_bytes(PNG)
    detailer = {"1": {"class_type": "FaceDetailer", "inputs": {"image": str(tmp_path / "a.png"), "denoise": "low"}}}
    with pytest.raises(WorkflowError, match="'denoise' is 'low'"):
        _run_workflow(detailer, tmp_path)
    with pytest.raises(WorkflowError, match="'aspect_ratio' is '5:4'"):
        _run_workflow({"1": {"class_type": "ResolutionSelector", "inputs": {"aspect_ratio": "5:4"}}}, tmp_path)


def test_good_workflow_values_are_used(tmp_path):
    big_seed = 2**53 + 1  # not exact as float
    _, calls = _run_workflow(_sampler_workflow(latent={"width": "320"}, sampler={"steps": 3.0, "cfg": "2.5", "seed": big_seed}), tmp_path)
    assert (calls[0]["width"], calls[0]["steps"], calls[0]["cfg_scale"], calls[0]["seed"]) == (320, 3, 2.5, big_seed)
    # Without a value the default stays.
    _, calls = _run_workflow(_sampler_workflow(), tmp_path)
    assert (calls[0]["steps"], calls[0]["cfg_scale"]) == (15, 7.0)
    # KSamplerAdvanced has other positions; its values were replaced by the defaults before.
    widgets = ["enable", 99, "fixed", 6, 1.5, "lcm", "sgm_uniform", 0, 10000, "disable"]
    _, calls = _run_workflow(_ui_sampler("KSamplerAdvanced", widgets), tmp_path)
    call = calls[0]
    assert (call["seed"], call["steps"], call["cfg_scale"], call["sampling_method"], call["schedule"]) == (99, 6, 1.5, "lcm", "sgm_uniform")


# --- face refinement (10)

def _with_face(run, monkeypatch, **patches):
    detailer = pytest.importorskip("amv_diffusion.detailer")
    from PIL import Image

    def base_image(cmd, **_):
        Image.new("RGB", (256, 256)).save(cmd[cmd.index("-o") + 1])
        return MagicMock(stdout=[], returncode=0)

    for name, value in patches.items():
        monkeypatch.setattr(detailer, name, value)
    return run(base_image, detail_faces=True)


def test_failed_face_refinement_is_in_the_result(run, monkeypatch, caplog):
    def broken(**_):
        raise TermuxDiffusionError("no memory")

    real = amv_diffusion.refine_face_regions
    result = _with_face(
        run, monkeypatch, detect_faces_on_image=lambda image: [(60, 60, 160, 160)],
        refine_face_regions=lambda **arguments: real(**{**arguments, "generator_func": broken}),
    )
    assert result.faces_detailed is False
    assert "0 of 1 faces" in result.warnings[0] and "no memory" in result.warnings[0]
    assert "0 of 1 faces" in caplog.text


def test_missing_face_detector_is_in_the_result(run, monkeypatch):
    with patch.dict(sys.modules, {"amv_vision": None, "cv2": None}):
        result = _with_face(run, monkeypatch)
    assert result.faces_detailed is False
    assert "No face detector" in result.warnings[0]


def test_refined_and_not_requested_faces(run, monkeypatch):
    def refine(**arguments):
        arguments["report"].update(faces_found=1, faces_refined=1, problems=[])

    result = _with_face(run, monkeypatch, refine_face_regions=refine)
    assert result.faces_detailed is True and result.warnings == []
    assert run(Engine((0, []))).faces_detailed is None


def test_failed_face_refinement_is_in_the_workflow_result(tmp_path):
    (tmp_path / "a.png").write_bytes(b"")
    from PIL import Image
    Image.new("RGB", (64, 64)).save(tmp_path / "a.png")
    workflow = {"1": {"class_type": "FaceDetailer", "inputs": {"image": str(tmp_path / "a.png")}}}
    with patch.dict(sys.modules, {"amv_vision": None, "cv2": None}):
        outcome, _ = _run_workflow(workflow, tmp_path)
    assert outcome.output_images == [tmp_path / "a.png"]
    assert "Node 1:" in outcome.warnings[0] and "not refined" in outcome.warnings[0]


# --- self-test stage 3 (9)

def _self_test(tmp_path, results, backend="vulkan"):
    engine = tmp_path / "sd-cli"
    engine.write_bytes(b"x")
    engine.chmod(0o755)
    stages = [types.SimpleNamespace(stage_id=i, stage_name=f"V{i}", result=r, detail_message=f"{r} detail") for i, r in results.items()]
    report = types.SimpleNamespace(
        stages=stages, passed_stages=7, recommended_backend="vulkan_driver_only", overall_success=False, device_name="Test GPU")
    vulkan = MagicMock()
    vulkan.Doctor.return_value.run_self_test.return_value = report
    answer = subprocess.CompletedProcess([], 0, stdout="Usage: Vulkan0", stderr="")
    with patch.dict(sys.modules, {"ameva_runtime": MagicMock(vulkan=vulkan)}), \
         patch.object(selftest, "_SELF_TEST_CACHE", {}), patch("amv_diffusion.selftest.subprocess.run", return_value=answer):
        return selftest.run_binary_self_test(engine, expected_backend=backend)


def test_stage3_is_a_real_calculation_or_skipped(tmp_path, capsys):
    assert _self_test(tmp_path, {9: "PASS", 10: "PASS"}).stage3_compute_passed is True
    wrong = _self_test(tmp_path, {9: "PASS", 10: "FAIL"})
    assert wrong.stage3_compute_passed is False and wrong.error_code == "E_VULKAN_COMPUTE_FAILED"
    capsys.readouterr()
    skipped = _self_test(tmp_path, {9: "SKIP", 10: "SKIP"})
    assert skipped.stage2_probe_passed is True and skipped.stage3_compute_passed is None
    assert "skipped" in capsys.readouterr().out
    assert _self_test(tmp_path, {}, backend="cpu").stage3_compute_passed is None


# --- memory options of the CLI (12)

def _memory_check(tmp_path, options, meminfo):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"\x00" * (3 * 1024 * 1024))
    done = MagicMock()
    with patch("amv_diffusion.safety._read_meminfo", return_value=meminfo, create=True), \
         patch("amv_diffusion.cli.generate", return_value=done) as start:
        assert cli.main(["generate", "a red apple", "--model", str(model), *options]) == 0
    assert start.called  # only a warning, the run always starts


@pytest.mark.parametrize("options, meminfo, warned", [
    ([], (8.0, 4.0, 0.0, 0.0), False),
    (["--safe-budget", "0.5"], (8.0, 4.0, 0.0, 0.0), True),
    (["--safe-budget", "0.5"], (8.0, 4.0, 8.0, 8.0), False),
    (["--safe-budget", "0.5", "--swap-allowance", "0"], (8.0, 4.0, 8.0, 8.0), True),
    (["--safe-budget", "0.5", "--full-accel"], (8.0, 4.0, 0.0, 0.0), False),
    ([], None, False),  # memory is not measurable: no claim
])
def test_memory_options_decide_about_the_warning(tmp_path, capsys, options, meminfo, warned):
    _memory_check(tmp_path, options, meminfo)
    assert ("The model files need about 3 MB" in capsys.readouterr().err) is warned


def test_unusable_swap_allowance_is_named(tmp_path, capsys):
    _memory_check(tmp_path, ["--swap-allowance", "lots"], (8.0, 4.0, 0.0, 0.0))
    assert "'lots'" in capsys.readouterr().err


# --- swallowed errors (13)

def test_failed_engine_download_names_the_cause(tmp_path, caplog, monkeypatch):
    monkeypatch.setenv("TERMUX_DIFFUSION_CACHE", str(tmp_path))
    with patch.object(installer, "atomic_download_file", side_effect=OSError("name resolution failed")), \
         patch.object(installer, "is_android_termux", return_value=True), patch.object(installer, "is_arm64", return_value=True), \
         caplog.at_level(logging.WARNING), pytest.raises(TermuxDiffusionError):
        installer.provision_engine(force=True, install_mode="prebuilt-only")
    assert "name resolution failed" in caplog.text


def test_failing_progress_receiver_is_reported_once(run, caplog):
    def broken(info):
        raise RuntimeError("receiver is gone")

    with caplog.at_level(logging.WARNING):
        run(Engine((0, ["loading model", "decoding"])), progress_callback=broken)
    assert caplog.text.count("receiver is gone") == 1


def test_skipped_gpu_settings_are_reported(run, caplog):
    with patch.dict(sys.modules, {"ameva_runtime": None}), caplog.at_level(logging.WARNING):
        run(Engine((0, [])), backend="vulkan", device="auto")
    assert "GPU settings of amv-runtime were not applied" in caplog.text


def test_unusable_output_folder_is_reported(tmp_path, caplog, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("TERMUX_DIFFUSION_OUTPUT_DIR", str(blocker / "images"))
    from amv_diffusion.platform import get_galaxy_gallery_dir
    with caplog.at_level(logging.WARNING):
        get_galaxy_gallery_dir()
    assert "cannot be used" in caplog.text


# --- versions and names (4, 14, 15)

def test_every_version_is_the_same():
    version = amv_diffusion.__version__
    assert json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"] == version
    assert re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1) == version
    assert re.search(r'^    version="(.+)"', (ROOT / "setup.py").read_text(encoding="utf-8"), re.M).group(1) == version
    assert web.DiffusionWebHandler.server_version == f"AmvDiffusionWeb/{version}"
    assert (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").startswith(f"# v{version} ")


def test_component_reports_the_package_version():
    pytest.importorskip("ameva_component")
    from amv_diffusion.control.component import DiffusionControl
    assert DiffusionControl._get_version(None) == amv_diffusion.__version__
    # A missing package version must not turn into an old one.
    source = (ROOT / "amv_diffusion" / "control" / "component.py").read_text(encoding="utf-8")
    assert not re.search(r'"\d+\.\d+\.\d+"', source)


def test_user_agents_carry_the_package_version():
    pattern = re.compile(r"amv-diffusion[a-z-]*/\d")
    files = [*(ROOT / "amv_diffusion").rglob("*.py"), ROOT / "index.js", *(ROOT / "bin").glob("*.js")]
    assert [f.name for f in files if pattern.search(f.read_text(encoding="utf-8"))] == []


def test_messages_name_the_current_packages():
    old = re.compile(r"ameva-runtime|@ameva/runtime|ameva-device-sdk|ameva-component-sdk|install ameva-cluster")
    files = [*(ROOT / "amv_diffusion").rglob("*.py"), ROOT / "scripts" / "install.sh", ROOT / "pyproject.toml"]
    assert [f.name for f in files if old.search(f.read_text(encoding="utf-8"))] == []


def test_gpu_extra_contains_the_module_that_a_gpu_request_needs():
    extra = re.search(r"^gpu = (\[.+\])$", (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    names = {re.split(r"[<>=]", item)[0] for item in json.loads(extra)}
    assert names == {"amv-runtime", "amv-device-sdk"}


# --- line endings of the packages

def test_scripts_have_unix_line_endings():
    """Android does not start a script whose first line ends with a carriage return."""
    scripts = []
    for path in ROOT.rglob("*"):
        if {".git", "node_modules", "thirdparty"} & set(path.relative_to(ROOT).parts) or not path.is_file():
            continue
        data = path.read_bytes()
        if path.suffix in (".sh", ".bash") or data.startswith(b"#!"):
            scripts.append((path.relative_to(ROOT).as_posix(), b"\r\n" in data))
    assert {"bin/cli.js", "scripts/install.sh"} <= {name for name, _ in scripts}
    assert [name for name, windows in scripts if windows] == []


def test_git_checks_out_unix_line_endings_on_windows():
    rules = (ROOT / ".gitattributes").read_text(encoding="utf-8").split("\n")
    assert "* text=auto eol=lf" in rules


def test_cpu_request_does_not_use_a_link_to_the_vulkan_engine(monkeypatch, tmp_path):
    """amv-runtime links bin/sd-cli to its Vulkan engine; seen on a Galaxy S21, where it did not start."""
    from amv_diffusion import engine

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    vulkan = tmp_path / "sd-cli-vulkan"
    vulkan.write_text("")
    vulkan.chmod(0o755)
    try:
        (bin_dir / "sd-cli").symlink_to(vulkan)
    except OSError:
        pytest.skip("this system does not allow symbolic links")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setattr(engine, "TERMUX_PREFIX", str(tmp_path))
    monkeypatch.setattr(engine, "get_engine_bin_dir", lambda: bin_dir)
    assert engine.get_binary_path("cpu") is None
    cpu = bin_dir / "sd-cli-cpu"
    cpu.write_text("")
    cpu.chmod(0o755)
    assert engine.get_binary_path("cpu") == cpu.resolve()
