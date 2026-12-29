# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""Core generation runner, argument builder, WakeLock wrapper, and gallery bridge."""



import asyncio

import ctypes
import difflib
import inspect
import json

import logging

import os

import queue

import re
import secrets

import signal

import subprocess

import sys

import threading

import time

from collections import deque

from dataclasses import dataclass, field

from pathlib import Path

from typing import Callable, Generator, Optional, Tuple, Union, List, Dict, Any



from .exceptions import (
    InferenceTimeoutError,
    ModelNotFoundError,
    OOMRiskError,
    PlatformNotSupportedError,
    ProvisioningError,
    TermuxDiffusionError,
)
from .hub import DEFAULT_PRESETS, find_local_model, list_presets, resolve_model_path

from .engine import get_binary_path, locate_sd_cli

from .installer import provision_engine

from .platform import (

    TermuxWakeLock,

    check_memory_safety,

    export_to_android_gallery,

    get_galaxy_gallery_dir,

    get_optimal_thread_count,

)





def get_default_cache_dir() -> Path:

    from .platform import get_default_cache_dir as _fn

    return _fn()

from .hardware import (

    TermuxExecutionGuard,

    get_kernel_physical_memory_gb,

)

from .cluster import (

    parse_cluster_rpc_spec,

    verify_rpc_cluster_nodes,

    verify_rpc_cluster_health,

    ClusterOptionForwarder,

    SequentialClusterPipeline,

)

from .exceptions import (

    ClusterConnectionError,

    ClusterConfigurationError,

)



logger = logging.getLogger("amv_diffusion.core")





PROGRESS_RE = re.compile(

    r'(?:\|[=>\s#]+\|\s*)?(?:step\s*)?(\d+)\s*/\s*(\d+)(?:\s*-\s*([\d\.]+)\s*(s/it|it/s))?',

    re.IGNORECASE

)





def _read_sys_gpu_busy() -> Optional[int]:

    """Query Linux/Android kernel sysfs GPU load percentage across Adreno, Mali, and generic nodes."""

    paths = [

        Path("/sys/kernel/gpu/gpu_busy"),

        Path("/sys/class/kgsl/kgsl-3d0/gpu_busy_percentage"),

        Path("/sys/class/kgsl/kgsl-3d0/devfreq/gpu_load"),

        Path("/sys/class/misc/mali0/device/utilization"),

        Path("/sys/devices/platform/13040000.mali/utilization"),

    ]

    for p in paths:

        try:

            if p.is_file():

                raw = p.read_text().strip().replace("%", "").split()[0]

                if raw.isdigit():

                    return int(raw)

        except Exception:

            continue

    return None





class GPUDutyCycleController:

    """Closed-loop GPU Duty Cycle & SurfaceFlinger/App preservation controller.



    Prevents GPU 100% saturation by injecting inter-step micro idle gaps (time-slicing),

    enabling Android SurfaceFlinger to render frames at 60/120Hz and preventing LMK SIGKILL.

    """



    def __init__(self, target_duty_cycle: int = 90, enabled: bool = False):

        self.target_duty_cycle = max(50, min(100, target_duty_cycle))

        self.enabled = enabled or (self.target_duty_cycle < 100)

        self.last_step = 0

        self.step_start_time = time.time()

        self.accumulated_sleep = 0.0



    def on_step(self, step: int, proc_pid: Optional[int] = None) -> float:

        """Called upon each denoising step completion. Injects dynamic gap if needed."""

        if not self.enabled or self.target_duty_cycle >= 100:

            return 0.0



        if step <= self.last_step:

            return 0.0



        now = time.time()

        step_duration = max(0.01, now - self.step_start_time)

        self.step_start_time = now

        self.last_step = step



        # Calculate duty cycle gap:

        # target_duty = (compute_time / (compute_time + gap_time)) * 100

        # gap_time = compute_time * (100 - target_duty) / target_duty

        ratio = (100 - self.target_duty_cycle) / float(self.target_duty_cycle)

        gap_sec = min(0.5, max(0.015, step_duration * ratio))



        # Check real-time GPU load if available

        gpu_busy = _read_sys_gpu_busy()

        if gpu_busy is not None and gpu_busy > self.target_duty_cycle:

            excess = (gpu_busy - self.target_duty_cycle) / 10.0

            gap_sec = min(0.8, gap_sec * (1.0 + excess))



        # Inject micro-gap via SIGSTOP/SIGCONT if on Linux/Android and PID valid

        injected = 0.0

        if proc_pid and hasattr(os, "kill") and hasattr(signal, "SIGSTOP") and hasattr(signal, "SIGCONT"):

            try:

                os.kill(proc_pid, signal.SIGSTOP)

                time.sleep(gap_sec)

                os.kill(proc_pid, signal.SIGCONT)

                injected = gap_sec

            except OSError:

                time.sleep(gap_sec)

                injected = gap_sec

        else:

            time.sleep(gap_sec)

            injected = gap_sec



        self.accumulated_sleep += injected

        logger.debug(

            "[DutyCycleController] Step %d: Injected %.3fs idle gap (Target: %d%%, Kernel GPU: %s%%)",

            step, injected, self.target_duty_cycle, gpu_busy

        )

        return injected





def _read_process_rss_mb(pid: int) -> Optional[float]:

    """Query process resident set size (VmRSS) from Linux procfs."""

    try:

        p = Path(f"/proc/{pid}/status")

        if p.is_file():

            for line in p.read_text().splitlines():

                if line.startswith("VmRSS:"):

                    parts = line.split()

                    if len(parts) >= 2:

                        return round(int(parts[1]) / 1024.0, 1)

    except Exception:

        pass

    return None





@dataclass

class ProgressInfo:

    """Real-time progress snapshot during diffusion inference."""

    phase: str                      # "init" | "loading_model" | "encoding_prompt" | "sampling" | "decoding_vae" | "complete" | "error"

    step: int = 0                   # Current denoising step (e.g. 3)

    total_steps: int = 0            # Total denoising steps (e.g. 8)

    percent: float = 0.0            # Completion percentage (0.0 - 100.0)

    eta_seconds: Optional[float] = None

    speed_s_per_it: Optional[float] = None

    gpu_busy: Optional[int] = None

    rss_mb: Optional[float] = None

    raw_message: str = ""

    output_path: Optional[str] = None

    elapsed_seconds: Optional[float] = None



    def to_dict(self) -> dict:

        return {

            "event": "progress" if self.phase == "sampling" else ("complete" if self.phase == "complete" else "phase"),

            "phase": self.phase,

            "step": self.step,

            "total_steps": self.total_steps,

            "percent": round(self.percent, 1),

            "eta_seconds": round(self.eta_seconds, 1) if self.eta_seconds is not None else None,

            "speed_s": round(self.speed_s_per_it, 2) if self.speed_s_per_it is not None else None,

            "gpu_busy": self.gpu_busy,

            "rss_mb": self.rss_mb,

            "output_path": str(self.output_path) if self.output_path else None,

            "elapsed_seconds": round(self.elapsed_seconds, 2) if self.elapsed_seconds is not None else None,

            "timestamp": time.time(),

        }







VALID_SAMPLERS = {

    "euler", "euler_a", "heun", "dpm2", "dpm++2s_a", "dpm++2m", "dpm++2mv2",

    "ipndm", "ipndm_v", "lcm", "ddim_trailing", "tcd", "res_multistep", "res_2s",

    "er_sde", "euler_cfg_pp", "euler_a_cfg_pp", "euler_ge", "dpm++2m_sde", "dpm++2m_sde_bt", "lms"

}

# ComfyUI workflows, also the built-in ones, call the plain schedule "normal"; the engine calls it "discrete".
SCHEDULER_ALIASES = {"normal": "discrete"}

VALID_SCHEDULERS = {

    "default", "discrete", "karras", "exponential", "ays", "gits", "sgm_uniform",

    "simple", "smoothstep", "kl_optimal", "lcm", "bong_tangent", "ltx2", "logit_normal",

    "flux2", "flux", "beta"

}





@dataclass

class GenerationResult:

    """Encapsulates the output and metadata of an AI diffusion generation task."""

    path: Path

    gallery_path: Optional[Path]

    prompt: str

    negative_prompt: Optional[str]

    model: str

    device: str

    steps: int

    cfg_scale: float

    width: int

    height: int

    seed: int

    elapsed_sec: float

    sampling_method: Optional[str] = None

    schedule: Optional[str] = None

    vae_tiling: bool = False

    init_img: Optional[Path] = None

    strength: Optional[float] = None

    lora_dir: Optional[Path] = None

    clip_skip: Optional[int] = None

    control_net: Optional[Path] = None

    control_image: Optional[Path] = None

    control_strength: Optional[float] = None

    taesd: Optional[Path] = None

    rpc: Optional[str] = None

    tensor_split: Optional[str] = None

    cluster_rpc_servers: Optional[List[str]] = None

    cluster_split_mode: Optional[str] = None

    cluster_tensor_split: Optional[str] = None

    cluster_vram_budget: Optional[str] = None

    extra_args: Optional[List[str]] = None

    isolated_stages: bool = False

    # Face refinement: None = not requested, False = requested but not (completely) done.
    faces_detailed: Optional[bool] = None

    # What did not work although an image was made.
    warnings: List[str] = field(default_factory=list)


    def __str__(self) -> str:

        return f"<GenerationResult path='{self.path}' device='{self.device}' elapsed={self.elapsed_sec:.1f}s>"





import signal



def _is_image_file(path: Path) -> bool:
    """Whether the engine really wrote an image: a full disk leaves an empty or cut-off file."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    return len(head) > 8 and head.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8", b"RIFF"))


def _engine_child_setup(parent_pid: int, lower_priority: bool) -> Callable[[], None]:
    """What the engine process does before it starts: end together with this program, also after SIGKILL.

    Without this the engine goes on alone for minutes and keeps the memory of the device. The signal is
    tied to the thread that starts the engine; that thread also waits for it.
    """
    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):  # not Linux or Android
        prctl = None

    def setup() -> None:
        if lower_priority:
            os.nice(10)
        if prctl is not None:
            prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
            if os.getppid() != parent_pid:
                os._exit(1)  # the program ended before the call above

    return setup


def _engine_process_group(pid: int) -> int:
    """Return the process group of the engine, but never the group of this program.

    The engine normally starts in the group of its caller. A signal to that group would also end the
    caller, for example the web server, so this case is refused and only the engine itself is signalled.
    """
    pgid = os.getpgid(pid)
    if pgid == os.getpgrp():
        raise PermissionError("the engine shares the process group of its caller")
    return pgid


def _safe_kill_process(proc: Optional[subprocess.Popen], timeout: float = 2.0) -> None:

    """Safely terminate and reap child process groups with granular exception handling and zero zombie leak."""

    if proc is None:

        return



    try:

        if proc.poll() is not None:

            return

    except (OSError, ValueError) as poll_err:

        logger.debug("Process poll inspection note: %s", poll_err)

        return



    pid = getattr(proc, "pid", None)

    if pid is None:

        return



    logger.warning("Initiating child process termination (PID: %s)...", pid)



    # Step 1: Graceful termination attempt (SIGTERM / proc.terminate)

    try:

        if sys.platform != "win32":

            try:

                pgid = _engine_process_group(pid)

                os.killpg(pgid, signal.SIGTERM)

            except ProcessLookupError:

                logger.debug("Process group (PGID: %s) already exited.", pid)

                return

            except (OSError, PermissionError) as pg_err:

                logger.debug("killpg SIGTERM note (PGID: %s): %s, falling back to proc.terminate()", pid, pg_err)

                proc.terminate()

        else:

            proc.terminate()



        try:

            proc.wait(timeout=timeout)

            logger.debug("Child process (PID: %s) gracefully exited on SIGTERM.", pid)

            return

        except subprocess.TimeoutExpired:

            logger.warning(

                "Child process (PID: %s) did not exit within %.1fs, escalating to SIGKILL...",

                pid,

                timeout,

            )

    except ProcessLookupError:

        logger.debug("Child process (PID: %s) already terminated before SIGTERM dispatch.", pid)

        return

    except PermissionError as perm_err:

        logger.warning("Permission denied while sending SIGTERM to PID %s: %s", pid, perm_err)

    except OSError as os_err:

        logger.warning("OS error during SIGTERM dispatch to PID %s: %s", pid, os_err)



    # Step 2: Forceful termination (SIGKILL / proc.kill)

    try:

        if sys.platform != "win32":

            try:

                pgid = _engine_process_group(pid)

                os.killpg(pgid, signal.SIGKILL)

            except ProcessLookupError:

                logger.debug("Process group (PGID: %s) already terminated.", pid)

                return

            except (OSError, PermissionError) as pg_err:

                logger.debug("killpg SIGKILL note (PGID: %s): %s, falling back to proc.kill()", pid, pg_err)

                proc.kill()

        else:

            proc.kill()



        try:

            proc.wait(timeout=2.0)

            logger.debug("Child process (PID: %s) forcefully terminated and reaped.", pid)

        except subprocess.TimeoutExpired:

            logger.error("Child process (PID: %s) did not exit after SIGKILL (kernel D-state or pending I/O).", pid)

    except ProcessLookupError:

        logger.debug("Child process (PID: %s) already reaped before SIGKILL.", pid)

    except PermissionError as perm_err:

        logger.error("Permission denied while sending SIGKILL to PID %s: %s", pid, perm_err)

    except OSError as os_err:

        logger.error("OS error during SIGKILL dispatch to PID %s: %s", pid, os_err)





_ENGINE_ERROR = re.compile(
    r"^\W*(?:\S+:\s*)?(?:fatal\s+)?error\b|\[error\s*\]|GGML_ASSERT|terminate called|CANNOT LINK EXECUTABLE", re.IGNORECASE
)


def _engine_error_lines(log_lines: List[str], limit: int = 5) -> List[str]:
    """The lines in which the engine names its own problem, for example 'error: unknown argument: --x'.

    The engine prints its whole usage text after such a line, so the end of the output is not enough.
    """
    # Lines of the usage text start with an option or are indented descriptions of one.
    lines = [line.strip() for line in dict.fromkeys(log_lines) if not line.lstrip().startswith("-")]
    found = [line for line in lines if _ENGINE_ERROR.search(line)]
    if not found:
        found = [line for line in lines if "error" in line.lower() or "failed" in line.lower()]
    return found[:limit]


def _describe_engine_failure(returncode: int, log_lines: List[str]) -> str:
    """Message for an engine that stopped with an error, with the engine's own error line first."""
    message = f"Engine process failed with return code {returncode}"
    if returncode < 0:
        try:
            message += f" ({signal.Signals(-returncode).name})"
        except ValueError:
            pass  # Not a signal number on this system; the return code is in the message.
    errors = _engine_error_lines(log_lines)
    if errors:
        message += f": {errors[0]}"
    tail = [line for line in log_lines[-5:] if line not in errors]
    details = "\n".join(errors[1:] + tail)
    if details:
        return f"{message}\nDetails:\n{details}"
    return message if errors else f"{message}\nThe engine printed no output."


DEFAULT_QUALITY_GUARD_NEGATIVE_PROMPT = "lowres, bad quality, blur, deformed, distorted, extra limbs, artifacts"

_global_default_negative_prompt: Optional[str] = None

_negative_prompt_lock = threading.Lock()





def get_default_negative_prompt() -> Optional[str]:

    """Get the currently configured default negative prompt (None by default)."""

    with _negative_prompt_lock:

        return _global_default_negative_prompt





def set_default_negative_prompt(prompt: Optional[str]) -> None:

    """Set or clear the default negative prompt used across generate() calls.

    

    Args:

        prompt: Custom negative prompt string, or None to disable default negative guidance.

    """

    global _global_default_negative_prompt

    with _negative_prompt_lock:

        if prompt is not None and not str(prompt).strip():

            _global_default_negative_prompt = None

        else:

            _global_default_negative_prompt = str(prompt).strip() if prompt is not None else None





def get_quality_guard_negative_prompt() -> str:

    """Return the recommended standard quality-guard negative prompt."""

    return DEFAULT_QUALITY_GUARD_NEGATIVE_PROMPT





def get_model_file_size(model_name_or_path: Union[str, Path, None]) -> Optional[int]:
    """Size in bytes of a model that is on this device: 0 without a model, None when the size is unknown.

    Nothing is downloaded.
    """
    if not model_name_or_path:
        return 0
    name = str(model_name_or_path).strip()
    path = find_local_model(name) or Path(get_default_cache_dir()) / "models" / Path(name).name
    if not path.is_file():
        return None
    try:
        return path.stat().st_size
    except OSError as exc:
        logger.warning("Size of model '%s' is unknown: %s", path, exc)
        return None


def _resolve_taesd_path(taesd: Union[str, Path], flux_latents: bool) -> Path:
    """File of the fast decoder (TAESD). A decoder that is known as a preset is downloaded when it is missing."""
    name = str(taesd).strip()
    if name.lower() not in ("auto", "true", "1", "taef1", "flux"):
        cached = Path(get_default_cache_dir()) / "models" / name
        if cached.is_file() and not Path(name).is_file():
            return cached.resolve()
        try:
            return resolve_model_path(name)
        except ModelNotFoundError as exc:
            raise FileNotFoundError(
                f"[amv-diffusion] TAESD fast VAE model file not found: '{taesd}'\n"
                f"  -> Remedy: Check TAESD file path or omit --taesd to use standard built-in VAE."
            ) from exc
    # The decoder belongs to the model family: taef1 reads 16 channels (FLUX, Z-Image), taesd reads 4 (SD 1.x, 2.x).
    models = Path(get_default_cache_dir()) / "models"
    if flux_latents or name.lower() in ("taef1", "flux"):
        candidates = [
            models / "taef1.safetensors",
            Path(os.environ.get("HOME", "/data/data/com.termux/files/home")) / ".cache" / "termux-diffusion" / "models" / "taef1.safetensors",
        ]
    else:
        candidates = [models / "taesd.safetensors"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    if flux_latents or name.lower() in ("taef1", "flux"):
        return resolve_model_path("taef1")
    raise FileNotFoundError(
        f"[amv-diffusion] The fast decoder for this model family is not there: '{candidates[0]}'.\n"
        f"  -> Remedy: leave out --taesd, or save the decoder that fits your model "
        f"(for SD 1.x: madebyollin/taesd on Hugging Face) under this name or pass its path. "
        f"taef1.safetensors is only for FLUX and Z-Image."
    )





def resolve_vram_and_streaming_policy(

    user_max_vram: Optional[str],

    user_stream_layers: bool,

    model_bytes: Optional[int],
    llm_bytes: Optional[int] = 0,
    vae_bytes: Optional[int] = 0,

) -> Tuple[Optional[str], bool, str]:

    """Resolves VRAM budget and streaming mode with explicit user override priority.



    Computes total co-resident memory (DiT + LLM text encoder + VAE) to prevent

    underestimating DRAM pressure on mobile devices with strict LMKD policies.



    Returns:

        (effective_max_vram, effective_stream_layers, reason_description)

    """

    # 1. User Explicit Override Priority

    if user_max_vram is not None or user_stream_layers:

        val = str(user_max_vram).strip() if user_max_vram is not None else None

        if val in ("0", "none", "disable", "unlimited", "vulkan0=0"):

            return None, False, "User explicit: Full In-VRAM residency (graph splitting disabled)"

        return val, user_stream_layers, f"User explicit override: max_vram={val}, stream={user_stream_layers}"



    if model_bytes is None or llm_bytes is None or vae_bytes is None:
        return "vulkan0=1", True, "Size of the model files is unknown -> 1GB VRAM limit with layer streaming"


    # 2. Query Deterministic Physical Memory from Linux Kernel
    mem_total_gb, mem_avail_gb = get_kernel_physical_memory_gb()

    total_co_resident_bytes = model_bytes + llm_bytes + vae_bytes

    total_co_resident_gb = total_co_resident_bytes / (1024 ** 3)

    required_safe_ram = total_co_resident_gb + 1.2  # Total weights + VRAM scratch buffers + OS Safety Margin



    # [Tier 1: Flagship Full In-VRAM Residency]

    # Requires sufficient unpinned physical DRAM to hold all active models and graphics buffers

    if mem_avail_gb >= required_safe_ram:

        return None, False, f"Tier 1 Flagship Auto-Scale: Avail {mem_avail_gb}GB >= Safe {required_safe_ram:.1f}GB (RAM {mem_total_gb}GB) -> Full In-VRAM Residency"



    # [Tier 2: Balanced Chunk Buffer (No Layer Streaming)]

    # Eligible only if available physical DRAM can safely absorb co-resident weights + chunk scratch buffers (~4.5GB+)

    elif mem_avail_gb >= 4.5 or (mem_avail_gb >= total_co_resident_gb * 0.75 and mem_total_gb >= 9.0):

        return "vulkan0=1.5", False, f"Tier 2 Balanced Auto-Scale: Avail {mem_avail_gb}GB (RAM {mem_total_gb}GB, Co-res {total_co_resident_gb:.1f}GB) -> 1.5GB Chunk VRAM Buffer"



    # [Tier 3: Constrained Lifeboat Streaming]

    # Strictly enforced on memory-constrained devices (e.g. S21 8GB with 3.1GB avail, A35 6GB with 2.0GB avail)

    # to prevent Android lmkd SIGKILL when heavy LLM and DiT models are co-resident.

    else:

        return "vulkan0=1", True, f"Tier 3 Constrained Auto-Scale: Avail {mem_avail_gb}GB < Co-res Safe {required_safe_ram:.1f}GB (RAM {mem_total_gb}GB) -> 1MB Layer-Streaming Lifeboat"





def _other_names(
    given: Dict[str, Any],
    model: Any,
    sampling_method: Optional[str],
    output: Optional[Union[str, Path]],
) -> Tuple[Any, Optional[str], Optional[Union[str, Path]]]:
    """Take the names of the command line and of the Node.js package out of `given`: preset, sampler, output_path."""
    found = []
    for other, name, value, default in (
        ("preset", "model", model, "realistic"),
        ("sampler", "sampling_method", sampling_method, None),
        ("output_path", "output", output, None),
    ):
        wanted = given.pop(other, None)
        if wanted is not None:
            if value != default and str(value) != str(wanted):
                raise ValueError(f"{other}={wanted!r} and {name}={value!r} mean the same argument. Give one of them.")
            value = wanted
        found.append(value)
    return tuple(found)


def _refuse_unknown_options(sd_cli: Path, flags: List[str], backend: str) -> None:
    """End before gigabytes are downloaded when the engine does not know an option.

    The engine itself says which options it has. If it does not answer, nothing is refused here.
    """
    flags = [str(flag).split("=", 1)[0] for flag in flags if re.match(r"--[A-Za-z]", str(flag))]
    if not flags or not Path(sd_cli).is_file():
        return
    from .platform import get_clean_execution_env

    try:
        answer = subprocess.run(
            [str(sd_cli), "--help"], capture_output=True, text=True, errors="replace", timeout=15,
            env=get_clean_execution_env(backend=backend),  # the CPU engine does not start without its libraries
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("The options of '%s' could not be read: %s", sd_cli, exc)
        return
    known = set(re.findall(r"--[A-Za-z][\w-]*", answer.stdout + answer.stderr))
    if "--prompt" not in known:
        logger.warning("The options of '%s' could not be read (exit code %s): %s", sd_cli, answer.returncode,
                       (answer.stderr or answer.stdout).strip()[:300])
        return
    for flag in flags:
        if flag not in known:
            names = sorted(known | {"--preset", "--sampler", "--output-path"}
                           | {"--" + name.replace("_", "-") for name in inspect.signature(generate).parameters})
            close = difflib.get_close_matches(flag, names, n=1)
            raise ValueError(
                f"Unknown option '{flag}'" + (f", did you mean '{close[0]}'?" if close else ".")
                + " No model was downloaded and nothing was run."
            )


def generate(

    prompt: str,

    model: str = "realistic",

    negative_prompt: Optional[str] = None,

    device: str = "auto",

    steps: Optional[int] = None,

    cfg_scale: Optional[float] = None,

    guidance: Optional[float] = None,

    width: int = 512,

    height: int = 512,

    seed: int = -1,

    threads: Optional[int] = None,

    output: Optional[Union[str, Path]] = None,

    sampling_method: Optional[str] = None,

    schedule: Optional[str] = None,

    vae_tiling: bool = False,

    init_img: Optional[Union[str, Path]] = None,

    strength: Optional[float] = None,

    lora_dir: Optional[Union[str, Path]] = None,

    clip_skip: Optional[int] = None,

    control_net: Optional[Union[str, Path]] = None,

    control_image: Optional[Union[str, Path]] = None,

    control_strength: Optional[float] = None,

    taesd: Optional[Union[str, Path]] = None,

    llm: Optional[Union[str, Path]] = None,

    diffusion_model: Optional[Union[str, Path]] = None,

    vae: Optional[Union[str, Path]] = None,

    clip_l: Optional[Union[str, Path]] = None,

    diffusion_fa: bool = False,

    offload_to_cpu: bool = False,

    clip_on_cpu: bool = False,

    vae_on_cpu: bool = False,

    mmap: bool = True,

    max_vram: Optional[str] = None,

    stream_layers: bool = False,

    params_backend: Optional[str] = None,

    custom_backend: Optional[str] = None,

    vae_format: Optional[str] = None,

    flow_shift: Optional[float] = None,

    rpc: Optional[str] = None,

    tensor_split: Optional[str] = None,

    cluster_rpc_servers: Optional[Union[str, List[str]]] = None,

    cluster_split_mode: Optional[str] = None,

    cluster_tensor_split: Optional[str] = None,

    cluster_vram_budget: Optional[str] = None,

    detail_faces: bool = False,

    detailer_strength: float = 0.35,

    detailer_steps: int = 2,

    detailer_padding: float = 1.45,

    export_gallery: bool = True,

    wake_lock: bool = False,

    low_ram_guard: bool = True,

    auto_provision: bool = False,

    strict_vulkan: bool = False,

    no_cache: bool = False,

    progress: bool = False,

    json_progress: bool = False,

    progress_file: Optional[Union[str, Path]] = None,

    progress_callback: Optional[Callable[[ProgressInfo], None]] = None,

    timeout: int = 1800,

    extra_args: Optional[List[str]] = None,

    isolate_text_encoder: bool = False,

    sequential_stages: bool = False,

    safe_mode: bool = False,

    keep_apps_alive: bool = False,

    gpu_duty_cycle: Optional[int] = None,

    _cancel_event: Optional[threading.Event] = None,

    _proc_holder: Optional[list] = None,

    **extra_kwargs: Any,

) -> GenerationResult:

    """Generate an AI image on Samsung Galaxy / Android Termux using Bionic native C++ diffusion.

    

    Args:

        prompt: Detailed text description of the desired image.

        model: Preset keyword ('realistic', 'speed', 'sdxs', 'turbo', 'anime'), custom repo ('org/repo/file.gguf'), direct URL, or path to .gguf file.

        negative_prompt: Optional negative text guidance describing elements to avoid (default: None).

        device: Computing device ('auto', 'gpu', 'vulkan', 'cpu', 'opencl', 'npu', 'tpu'). Default is 'auto'.

        steps: Number of denoising steps (default determined by preset, e.g. 10).

        cfg_scale: Classifier-Free Guidance scale (default determined by preset, e.g. 4.0).

        width: Output image width in pixels (default: 512).

        height: Output image height in pixels (default: 512).

        seed: Sampling RNG seed (-1 for random).

        threads: Number of CPU threads (defaults to optimal big-core cluster count, e.g. 4).

        output: Destination output filename or path.

        preset, sampler, output_path: Other names of model, sampling_method and output.
        sampling_method: Sampler algorithm ('euler', 'euler_a', 'heun', 'dpm2', 'dpm++2s_a', 'dpm++2m', 'dpm++2mv2', 'ipndm', 'lcm').

        schedule: Noise schedule algorithm ('default', 'discrete', 'karras', 'exponential', 'ays', 'gits').

        vae_tiling: Whether to enable VAE tiling to reduce peak memory during final image decoding by ~70%.

        init_img: Path to initial image for Img2Img synthesis.

        strength: Img2Img denoising strength (0.0 to 1.0, default: 0.75).

        lora_dir: Directory containing .gguf/.safetensors LoRA adapter weights.

        clip_skip: Number of CLIP layers to skip (1 or 2, default: None).

        control_net: Path to ControlNet model file.

        control_image: Path to ControlNet hint/guide image (e.g. pose, edges).

        control_strength: ControlNet influence strength (0.0 to 2.0, default: 0.9).

        taesd: Path to Tiny AutoEncoder (TAESD) model for ultra-fast VAE decoding.

        rpc: Distributed RPC server addresses for remote worker offloading (e.g. '192.168.0.220:50052').

        tensor_split: Weight offload fraction across distributed nodes (e.g. '50,50' or '60,40').

        export_gallery: Whether to copy image to Samsung Gallery and broadcast media scanner intent.

        wake_lock: Hold the Termux wake lock during the generation, so that it goes on with the screen
            off. It is released afterwards, also if you had set it yourself before.

        low_ram_guard: Whether to verify available memory before starting inference.

        auto_provision: Whether to automatically compile the native C++ engine if missing.

        safe_mode: Preserve SurfaceFlinger 60/120fps UI and background apps (nice +10, VAE Tiling, 90% GPU duty cycle).

        keep_apps_alive: Alias for safe_mode.

        gpu_duty_cycle: GPU load percentage cap (e.g. 90 for 90% duty cycle, 10% idle gap for SurfaceFlinger).

        no_cache: Has no effect. There is no prompt cache; the text encoder runs for every image.

        timeout: Maximum inference timeout in seconds (default: 1800s / 30m).

    

    Returns:

        GenerationResult: Object containing local path, gallery path, and inference metrics.

    """

    model, sampling_method, output = _other_names(extra_kwargs, model, sampling_method, output)
    call_args = dict(locals())  # Unchanged arguments for a second attempt on the CPU.
    call_args.update(call_args.pop("extra_kwargs"))
    warnings_found: List[str] = []


    if not prompt or not str(prompt).strip():
        raise ValueError("Prompt must not be empty.")

    if seed is None or seed < 0:
        # The engine uses a fixed seed when it gets none, so every image would be the same.
        seed = secrets.randbelow(2**32)



    if keep_apps_alive:

        safe_mode = True



    if safe_mode:

        if gpu_duty_cycle is None:

            gpu_duty_cycle = 90

        vae_tiling = True

        logger.info(

            "[SafeMode] Active: GPU duty cycle capped at %d%%, VAE tiling active, priority demoted to preserve SurfaceFlinger and background apps.",

            gpu_duty_cycle

        )



    duty_controller = GPUDutyCycleController(

        target_duty_cycle=gpu_duty_cycle if gpu_duty_cycle is not None else 100,

        enabled=(gpu_duty_cycle is not None and gpu_duty_cycle < 100) or safe_mode

    )



    device_mode = str(device or "auto").lower().strip()

    if device_mode not in ("cpu", "gpu", "opencl", "vulkan", "npu", "tpu", "auto"):

        raise ValueError(f"Invalid device '{device}'. Options: 'auto', 'gpu', 'vulkan', 'cpu', 'opencl', 'npu', 'tpu'.")



    # Resolve device to actual available backend using hardware probing

    from .hardware import resolve_device_backend, get_sd_cli_gpu_args, get_profile_gating_manager

    effective_device, ngl_layers = resolve_device_backend(device_mode)

    if strict_vulkan and effective_device not in ("vulkan", "gpu"):
        raise PlatformNotSupportedError(
            f"strict_vulkan (--strict-vulkan) allows Vulkan only, but device='{device}' runs on '{effective_device}' here. "
            "Nothing was run. Use device='vulkan' (--device vulkan), or leave strict_vulkan out."
        )



    # 0. Runtime Profile & Model Gating Validation (Zero Test Illusion)

    gating_mgr = get_profile_gating_manager()

    user_explicit_gpu = device_mode in ("vulkan", "gpu")

    is_safe, gate_reason = gating_mgr.validate_execution(model, effective_device, user_explicit=user_explicit_gpu)

    if not is_safe:


        raise PlatformNotSupportedError(

            f"[amv-diffusion] [GATING-BLOCKED] {gate_reason}"

        )



    # 1. Pre-flight Memory Safety Inspection (Informational only, non-blocking)

    if low_ram_guard:

        safe, msg = check_memory_safety(required_mb=1200)

        if not safe:

            logger.warning("Low RAM Warning: %s", msg)



    # 2. Locate or Auto-provision Native sd-cli Engine FIRST (before downloading 1.5GB model weights)

    sd_cli = locate_sd_cli(effective_device)

    if not sd_cli:

        if auto_provision:

            logger.info("sd-cli binary not found in standard paths. Attempting auto-provisioning as requested...")

            sd_cli = provision_engine(backend=effective_device)

        else:

            logger.error("sd-cli binary not found in standard paths and auto_provision=False.")

            raise ProvisioningError(

                "Native 'sd-cli' binary not found on this system. "

                "Run 'amv-diffusion install' or pass auto_provision=True to generate()."

            )



    _refuse_unknown_options(sd_cli, ClusterOptionForwarder.normalize_forward_args(extra_kwargs, extra_args=extra_args),
                            backend=effective_device)

    # 2.1 Strict Vulkan / GPU Validation (Fail-Fast: No Silent CPU Fallback)

    if device_mode in ("vulkan", "gpu") or strict_vulkan:

        from .selftest import run_binary_self_test


        test_res = run_binary_self_test(sd_cli, expected_backend="vulkan")

        if not test_res.stage1_load_passed and test_res.error_message:

            raise PlatformNotSupportedError(

                f"Strict Vulkan execution mode requested (device='{device}'), "

                f"but the active binary '{sd_cli.name}' failed Vulkan validation: {test_res.error_message}. "

                "Execution halted strictly without silent CPU fallback."
            )
        if test_res.error_message:
            logger.warning("Vulkan check of '%s': %s The engine is started on Vulkan anyway.", sd_cli.name, test_res.error_message)



    # 3. Model Weight Resolution and Local Caching

    if isinstance(model, dict):

        if "shift" in model and flow_shift is None:

            flow_shift = model["shift"]

        model = model.get("model", "realistic")



    model_str = str(model).lower().strip()

    is_z_image = "z-image" in model_str or "z_image" in model_str or "turbo-6b" in model_str or (diffusion_model and "z_image" in str(diffusion_model).lower())

    if is_z_image:

        if diffusion_model is None:

            if model_str.endswith(".gguf") or model_str.endswith(".safetensors") or "/" in model_str:

                diffusion_model = model

            else:

                diffusion_model = "z_image_turbo-Q2_K.gguf"

        if llm is None:

            llm = "Qwen3-4B-Instruct-2507-Q2_K.gguf"

        if vae is None and taesd is None:

            taef1_candidate = Path(get_default_cache_dir()) / "models" / "taef1.safetensors"

            if taef1_candidate.is_file():

                taesd = "taef1.safetensors"

            else:

                vae = "z_image_ae.safetensors"

        if vae_format is None:

            vae_format = "flux"

        if steps is None or steps == 10:

            steps = 4

        if cfg_scale is None or cfg_scale == 4.0:

            cfg_scale = 1.0

        if sampling_method is None:

            sampling_method = "euler"

        if schedule == "flux":

            schedule = None

        guidance = None
        # Fetch missing files first: the memory policy below needs their sizes.
        diffusion_model = resolve_model_path(str(diffusion_model))
        llm = resolve_model_path(str(llm))
        if taesd is not None and str(taesd).strip():
            taesd = _resolve_taesd_path(taesd, flux_latents=True)
        elif vae is not None and str(vae).strip():
            vae = resolve_model_path(str(vae))
        # Auto-apply mobile Vulkan memory-safe acceleration flags for 6B DiT

        if device_mode in ("vulkan", "gpu") or effective_device in ("vulkan", "gpu"):

            clip_on_cpu = True

            vae_on_cpu = True

            diffusion_fa = True



            # Autonomous Hardware-Aware VRAM Scaling (Co-resident Multi-Component Aware)

            model_size = get_model_file_size(diffusion_model or model)

            llm_size = get_model_file_size(llm) if llm else 0

            vae_size = get_model_file_size(taesd or vae)

            max_vram, stream_layers, policy_reason = resolve_vram_and_streaming_policy(

                user_max_vram=max_vram,

                user_stream_layers=stream_layers,

                model_bytes=model_size,

                llm_bytes=llm_size,

                vae_bytes=vae_size,

            )

            if params_backend is None:

                params_backend = "diffusion=cpu"
            safe_mode = True
            if gpu_duty_cycle is None:
                gpu_duty_cycle = 90
            vae_tiling = True

            logger.info("[amv-diffusion] [VRAM Policy] %s", policy_reason)



    if diffusion_model is not None and str(diffusion_model).strip():

        model_path = None

    else:

        model_path = resolve_model_path(model)



    # 4. Resolve CPU Thread Allocation and Sampling Steps

    presets = list_presets()

    preset_info = presets.get(str(model), {})

    if steps is None:

        steps = preset_info.get("default_steps", 10)

    if cfg_scale is None:

        cfg_scale = preset_info.get("default_cfg", 4.0)

    if schedule is None:

        schedule = preset_info.get("default_schedule")

    if sampling_method is None:

        sampling_method = preset_info.get("default_sampler")

    effective_guidance = guidance if guidance is not None else preset_info.get("default_guidance")

    if threads is None:

        threads = get_optimal_thread_count()



    # Determine default or explicit negative prompt

    effective_negative = negative_prompt

    if effective_negative is None:

        effective_negative = get_default_negative_prompt()



    # 4. Determine Output Destination

    timestamp = int(time.time())

    if output:

        out_path = Path(output).resolve()

    else:

        out_dir = get_galaxy_gallery_dir()

        out_path = out_dir / f"ai_gen_{timestamp}.png"



    out_path.parent.mkdir(parents=True, exist_ok=True)



    # 5. Build Subprocess Command List (100% List argv, Zero Shell Injection Vector)

    sanitized_prompt = str(prompt).strip().replace("\x00", "").replace("\r\n", " ").replace("\n", " ")

    cmd = [

        str(sd_cli),

        "-p", sanitized_prompt,

        "-W", str(width),

        "-H", str(height),

        "-t", str(threads),

        "--steps", str(steps),

        "--cfg-scale", str(cfg_scale),

        "-o", str(out_path)

    ]



    if diffusion_model is not None and str(diffusion_model).strip():

        cmd.extend(["--diffusion-model", str(resolve_model_path(str(diffusion_model)))])

    else:

        cmd.extend(["-m", str(model_path)])



    if llm is not None and str(llm).strip():

        cmd.extend(["--llm", str(resolve_model_path(str(llm)))])



    # 4.1 Resolve VAE or fast TAESD (AutoEncoder)

    effective_taesd_path = None

    if taesd is not None and str(taesd).strip():
        effective_taesd_path = _resolve_taesd_path(taesd, flux_latents=bool(is_z_image) or "flux" in f"{model_str} {diffusion_model or ''}".lower())

    if effective_taesd_path is not None:

        cmd.extend(["--taesd", str(effective_taesd_path)])

        logger.info("[amv-diffusion] Fast VAE enabled: Using TAESD '%s' (skipping heavy VAE)", effective_taesd_path.name)

    elif vae is not None and str(vae).strip():

        cmd.extend(["--vae", str(resolve_model_path(str(vae)))])



    if clip_l is not None and str(clip_l).strip():

        cmd.extend(["--clip_l", str(resolve_model_path(str(clip_l)))])



    if offload_to_cpu:

        cmd.append("--offload-to-cpu")



    if clip_on_cpu:

        cmd.append("--clip-on-cpu")



    if vae_on_cpu:

        cmd.append("--vae-on-cpu")



    if vae_format is not None and str(vae_format).strip():

        cmd.extend(["--vae-format", str(vae_format).strip()])



    if mmap:

        cmd.append("--mmap")



    if diffusion_fa:

        cmd.append("--diffusion-fa")

    if effective_guidance is not None:

        cmd.extend(["--guidance", str(effective_guidance)])

    if effective_negative:

        sanitized_neg = str(effective_negative).replace("\x00", "").replace("\r\n", " ").replace("\n", " ").strip()

        cmd.extend(["-n", sanitized_neg])

    cmd.extend(["--seed", str(seed)])

    # Append GPU offloading args from hardware detection

    cmd.extend(get_sd_cli_gpu_args(effective_device, ngl_layers))

    if custom_backend is not None and str(custom_backend).strip():

        cmd.extend(["--backend", str(custom_backend).strip()])

    elif effective_device in ("vulkan", "gpu"):

        b_clip = "cpu" if clip_on_cpu else "vulkan0"

        b_vae = "cpu" if vae_on_cpu else "vulkan0"

        cmd.extend(["--backend", f"clip={b_clip},diffusion=vulkan0,vae={b_vae}"])

    elif effective_device in ("opencl", "cl"):

        b_clip = "cpu" if clip_on_cpu else "cpu"

        b_vae = "cpu" if vae_on_cpu else "cpu"

        cmd.extend(["--backend", f"clip={b_clip},diffusion=GPUOpenCL,vae={b_vae}"])

        if params_backend is None:

            cmd.extend(["--params-backend", "clip=disk,diffusion=cpu"])

        if max_vram is None:

            cmd.extend(["--max-vram", "GPUOpenCL=1.0"])

        cmd.append("--disable-prefetch")



    # --- Unified Distributed RPC Cluster Configuration ---

    effective_rpc = cluster_rpc_servers if cluster_rpc_servers is not None else rpc

    cluster_nodes: List[str] = []

    if effective_rpc is not None and str(effective_rpc).strip():

        cluster_nodes = parse_cluster_rpc_spec(effective_rpc)

        if cluster_nodes:

            # Pre-flight check: verify TCP connectivity. Raises ClusterConnectionError if unreachable.

            verify_rpc_cluster_nodes(cluster_nodes, timeout=3.0)

            cmd.extend(["--rpc-servers", ",".join(cluster_nodes)])



    effective_split_mode = cluster_split_mode if cluster_split_mode is not None else (cluster_tensor_split or tensor_split)

    if effective_split_mode is not None and str(effective_split_mode).strip():

        sm_val = str(effective_split_mode).strip().lower()

        if sm_val in ("layer", "row"):

            cmd.extend(["--split-mode", sm_val])

        else:

            logger.info("tensor_split='%s' specified; sd-cli balances across --rpc-servers directly.", effective_split_mode)



    effective_max_vram = cluster_vram_budget or max_vram

    if effective_max_vram is not None and str(effective_max_vram).strip() not in ("", "0", "none", "disable", "unlimited", "vulkan0=0"):

        cmd.extend(["--max-vram", str(effective_max_vram).strip()])
    if stream_layers:
        cmd.append("--stream-layers")
    if params_backend is not None and str(params_backend).strip():
        cmd.extend(["--params-backend", str(params_backend).strip()])



    # --- Advanced TOP 7 Parameters Integration & Defense ---

    effective_sampler = None

    if sampling_method is not None and str(sampling_method).strip():

        sm_clean = str(sampling_method).lower().strip()

        if sm_clean in VALID_SAMPLERS:

            effective_sampler = sm_clean

            cmd.extend(["--sampling-method", sm_clean])

        else:

            warnings_found.append(f"Invalid sampling_method '{sampling_method}'; falling back to engine default ('euler_a').")

            logger.warning("%s Valid: %s", warnings_found[-1], ", ".join(sorted(VALID_SAMPLERS)))



    effective_schedule = None

    if schedule is not None and str(schedule).strip():

        sc_clean = str(schedule).lower().strip()

        sc_clean = SCHEDULER_ALIASES.get(sc_clean, sc_clean)

        if sc_clean in VALID_SCHEDULERS:

            effective_schedule = sc_clean

            if sc_clean != "default":

                cmd.extend(["--scheduler", sc_clean])

        else:

            warnings_found.append(f"Invalid schedule '{schedule}'; falling back to engine default ('default').")

            logger.warning("%s Valid: %s", warnings_found[-1], ", ".join(sorted(VALID_SCHEDULERS)))



    if flow_shift is not None:

        cmd.extend(["--flow-shift", str(flow_shift)])



    if vae_tiling:

        cmd.append("--vae-tiling")



    effective_init_path = None

    effective_strength = None

    if init_img is not None and str(init_img).strip():

        effective_init_path = Path(init_img).resolve()

        if not effective_init_path.is_file():

            raise FileNotFoundError(

                f"[amv-diffusion] Img2Img source image file does not exist.\n"

                f"  -> Input parameter: '{init_img}'\n"

                f"  -> Resolved absolute path: '{effective_init_path}'\n"

                f"  -> Remedy: Check if the image file exists and Termux storage permission ('termux-setup-storage') is granted."

            )

        cmd.extend(["-i", str(effective_init_path)])

        

        # Denoising strength for Img2Img

        if strength is not None:

            raw_s = float(strength)

            if raw_s < 0.0:

                logger.warning("Img2Img strength (%s) is below 0.0; auto-clamping to 0.0 (minimal change).", raw_s)

                effective_strength = 0.0

            elif raw_s > 1.0:

                logger.warning("Img2Img strength (%s) is above 1.0; auto-clamping to 1.0 (full regeneration).", raw_s)

                effective_strength = 1.0

            else:

                effective_strength = raw_s

        else:

            effective_strength = 0.75  # Standard Img2Img default

        cmd.extend(["--strength", str(effective_strength)])



    effective_lora_path = None

    if lora_dir is not None and str(lora_dir).strip():

        effective_lora_path = Path(lora_dir).resolve()

        if not effective_lora_path.is_dir():

            raise FileNotFoundError(

                f"[amv-diffusion] LoRA weights directory not found.\n"

                f"  -> Input parameter: '{lora_dir}'\n"

                f"  -> Resolved absolute path: '{effective_lora_path}'\n"

                f"  -> Remedy: Create directory or verify location containing .safetensors/.gguf LoRA adapters."

            )

        cmd.extend(["--lora-model-dir", str(effective_lora_path)])



    effective_clip_skip = None

    if clip_skip is not None:

        try:

            cs_val = int(clip_skip)

            if cs_val < 1:

                logger.warning("clip_skip (%s) is below 1; auto-clamping to 1.", cs_val)

                effective_clip_skip = 1

            elif cs_val > 2:

                logger.warning("clip_skip (%s) is above standard maximum 2; auto-clamping to 2.", cs_val)

                effective_clip_skip = 2

            else:

                effective_clip_skip = cs_val

            cmd.extend(["--clip-skip", str(effective_clip_skip)])

        except (ValueError, TypeError):

            warnings_found.append(f"Invalid clip_skip value '{clip_skip}'; skipping flag.")

            logger.warning(warnings_found[-1])



    effective_cnet_path = None

    effective_cimg_path = None

    effective_cstrength = None

    if control_net is not None and str(control_net).strip():

        effective_cnet_path = Path(control_net).resolve()

        if not effective_cnet_path.is_file():

            raise FileNotFoundError(

                f"[amv-diffusion] ControlNet model file not found.\n"

                f"  -> Input parameter: '{control_net}'\n"

                f"  -> Resolved absolute path: '{effective_cnet_path}'\n"

                f"  -> Remedy: Place valid ControlNet GGUF/model file at specified path."

            )

        cmd.extend(["--control-net", str(effective_cnet_path)])



        if control_image is not None and str(control_image).strip():

            effective_cimg_path = Path(control_image).resolve()

            if not effective_cimg_path.is_file():

                raise FileNotFoundError(

                    f"[amv-diffusion] ControlNet guide/hint image not found.\n"

                    f"  -> Input parameter: '{control_image}'\n"

                    f"  -> Resolved absolute path: '{effective_cimg_path}'\n"

                    f"  -> Remedy: Check existence of pose/edge reference image."

                )

            cmd.extend(["--control-image", str(effective_cimg_path)])



        if control_strength is not None:

            raw_cs = float(control_strength)

            if raw_cs < 0.0:

                logger.warning("ControlNet strength (%s) is below 0.0; auto-clamping to 0.0.", raw_cs)

                effective_cstrength = 0.0

            elif raw_cs > 2.0:

                logger.warning("ControlNet strength (%s) is above 2.0; auto-clamping to 2.0.", raw_cs)

                effective_cstrength = 2.0

            else:

                effective_cstrength = raw_cs

        else:

            effective_cstrength = 0.9

        cmd.extend(["--control-strength", str(effective_cstrength)])



    # 5.0.1 Transparent Sub-Engine Option Forwarding & Extra Argument Merging

    all_forwarded: List[str] = []

    if extra_args:

        all_forwarded.extend([str(a) for a in extra_args if str(a).strip()])

    if extra_kwargs:

        all_forwarded.extend(ClusterOptionForwarder.normalize_forward_args(extra_kwargs))

    if all_forwarded:

        cmd = ClusterOptionForwarder.merge_pass_through_args(cmd, all_forwarded)

        logger.info("[amv-diffusion] Merged %d pass-through / forwarded CLI options into engine argv.", len(all_forwarded))



    # 5.1 Configure Environment with companion library search paths (Termux native isolation)

    from .platform import get_clean_execution_env

    env = get_clean_execution_env(backend=effective_device)

    # Bypass debug CPU shadow checks on mobile Vulkan to unlock 10x throughput

    env.setdefault("GGML_VULKAN_SKIP_CHECKS", "999999999")

    # Throttle Vulkan nodes per submit to prevent Mali GPU kernel driver queue stall (do_sys_poll)

    env.setdefault("GGML_VK_MAX_NODES_PER_SUBMIT", "16")



    # 5.2 amv-runtime DiffusionAdapter Binding (Vulkan / GPU mode)

    if effective_device in ("vulkan", "gpu") or device_mode in ("vulkan", "gpu"):

        try:

            from ameva_runtime import vulkan as avr

            from ameva_runtime.vulkan.adapters import DiffusionAdapter



            avr_ctx = avr.get_or_create_context(device_mode)

            report = getattr(avr_ctx, "doctor", avr.Doctor()).run_self_test(verbose=False)



            class EngineProxy:

                def __init__(self, hw):

                    self.hw_profile = hw



            from .hardware import detect_hardware_profile

            engine_proxy = EngineProxy(detect_hardware_profile())

            binding = DiffusionAdapter.bind(engine_proxy, report)

            

            cfg = getattr(binding, "config", {})

            if cfg.get("unet_tiling") and "--vae-tiling" not in cmd:

                cmd.append("--vae-tiling")

            if cfg.get("is_mali") and "--diffusion-fa" not in cmd:

                cmd.append("--diffusion-fa")



            # Auto-inject mobile Vulkan HAL shim (Samsung GOS & BDA sanitizer) into process environment

            env = DiffusionAdapter.get_execution_env(env)

            # Re-sanitize LD_LIBRARY_PATH to eliminate Termux /usr/lib symbol collisions on Android Bionic

            cur_ld = env.get("LD_LIBRARY_PATH", "")

            prefix_str = str(Path(os.environ.get("PREFIX", "/data/data/com.termux/files/usr")) / "lib")

            parts = [p for p in cur_ld.split(":") if p and not p.startswith(prefix_str)]

            if parts:

                env["LD_LIBRARY_PATH"] = ":".join(parts)

            else:

                env.pop("LD_LIBRARY_PATH", None)



            logger.info(

                "[amv-diffusion] DiffusionAdapter bound: backend=%s, status=%s, LD_PRELOAD=%s",

                cfg.get("backend", "vulkan"),

                getattr(binding.status, "name", str(binding.status)),

                env.get("LD_PRELOAD", "None")

            )

        except Exception as e:

            if device_mode in ("gpu", "vulkan") or strict_vulkan:


                raise PlatformNotSupportedError(

                    f"[amv-diffusion] [FAIL-FAST] Vulkan execution requested (device='{device_mode}'), "

                    f"but hardware validation failed: {e}"
                ) from e
            logger.warning("GPU settings of amv-runtime were not applied: %s. The engine is started without them.", e)



    # Inject AMEVA isolated RPC companion library paths if available

    home_dir = Path(os.environ.get("HOME", os.path.expanduser("~")))

    rpc_lib_dir = home_dir / ".local" / "share" / "ameva" / "rpc_llama" / "bin"

    if rpc_lib_dir.is_dir():

        cur_ld = env.get("LD_LIBRARY_PATH", "")

        if str(rpc_lib_dir) not in cur_ld:

            env["LD_LIBRARY_PATH"] = f"{rpc_lib_dir}:{cur_ld}" if cur_ld else str(rpc_lib_dir)



    # Ensure Termux system lib is present for CPU baseline runs (unless in Vulkan or OpenCL route where it causes symbol shadowing)

    if effective_device not in ("vulkan", "gpu", "opencl", "cl"):

        termux_usr_lib = Path("/data/data/com.termux/files/usr/lib")

        if termux_usr_lib.is_dir():

            cur_ld = env.get("LD_LIBRARY_PATH", "")

            if str(termux_usr_lib) not in cur_ld:

                env["LD_LIBRARY_PATH"] = f"{cur_ld}:{termux_usr_lib}" if cur_ld else str(termux_usr_lib)



    # Inject OpenCL build companion directory if present

    opencl_bin_dir = home_dir / "sd-opencl-build" / "build" / "bin"

    if opencl_bin_dir.is_dir() and effective_device in ("opencl", "cl"):

        cur_ld = env.get("LD_LIBRARY_PATH", "")

        parts = [p for p in cur_ld.split(":") if p and not p.startswith("/data/data/com.termux/files/usr/lib")]

        env["LD_LIBRARY_PATH"] = ":".join([str(opencl_bin_dir)] + [p for p in parts if p != str(opencl_bin_dir)])



    logger.info("Executing diffusion inference: %s", " ".join(cmd[:6]) + " ...")

    print(f"[amv-diffusion] Command: {' '.join(cmd)}")

    print(f"[amv-diffusion] Processing inference with model='{model}' (steps={steps}, threads={threads}, device={device_mode})...")



    start_time = time.time()



    # 6. Execute with TermuxExecutionGuard (Android WakeLock + Niceness priority protection)

    with TermuxExecutionGuard(enable_wake_lock=wake_lock, boost_priority=not safe_mode, safe_mode=safe_mode):

        process = None

        watchdog = None
        try:

            popen_kwargs = {

                "stdout": subprocess.PIPE,

                "stderr": subprocess.STDOUT,

                "env": env,

            }

            if sys.platform != "win32":
                popen_kwargs["preexec_fn"] = _engine_child_setup(os.getpid(), lower_priority=safe_mode)



            process = subprocess.Popen(cmd, **popen_kwargs)

            # The output is read until the engine closes it, so a silent engine has to be ended from here.
            timed_out = threading.Event()

            def end_after_timeout() -> None:
                timed_out.set()
                _safe_kill_process(process)

            watchdog = threading.Timer(timeout, end_after_timeout)
            watchdog.daemon = True
            watchdog.start()

            if _proc_holder is not None:

                _proc_holder.append(process)

            if _cancel_event and _cancel_event.is_set():

                _safe_kill_process(process)

                raise TermuxDiffusionError("Inference cancelled by caller.")



            init_logs = []

            recent_logs = deque(maxlen=30)

            last_gpu_query = 0.0

            cached_gpu_busy = None

            pid = getattr(process, "pid", None)



            failed_receivers = set()


            def report_once(receiver: str, exc: Exception):

                level = logging.DEBUG if receiver in failed_receivers else logging.WARNING

                failed_receivers.add(receiver)

                logger.log(level, "Progress is not reported to the %s: %s: %s", receiver, type(exc).__name__, exc)



            def notify_progress(info: ProgressInfo):

                if progress_callback:

                    try:

                        progress_callback(info)

                    except Exception as _cb_err:

                        report_once("progress_callback", _cb_err)

                if json_progress:

                    sys.stdout.write(json.dumps(info.to_dict()) + "\n")

                    sys.stdout.flush()

                if progress:

                    if info.phase == "sampling" and info.total_steps > 0:

                        bar_len = 20

                        filled = int(round(bar_len * info.percent / 100.0))

                        bar = "=" * filled + (">" if filled < bar_len else "")

                        bar = bar.ljust(bar_len)

                        speed_str = f"{info.speed_s_per_it:.2f}s/it" if info.speed_s_per_it else ""

                        eta_str = f"ETA: {int(info.eta_seconds)}s" if info.eta_seconds is not None else ""

                        gpu_str = f"GPU: {info.gpu_busy}%" if info.gpu_busy is not None else ""

                        rss_str = f"RSS: {info.rss_mb:.0f}MB" if info.rss_mb is not None else ""

                        meta = " | ".join(p for p in [speed_str, eta_str, gpu_str, rss_str] if p)

                        meta_formatted = f" | {meta}" if meta else ""

                        sys.stderr.write(f"\r\033[36m[amv-diffusion]\033[0m [{bar}] {info.step}/{info.total_steps} ({info.percent:.1f}%){meta_formatted}\033[K")

                        sys.stderr.flush()

                    elif info.phase in ("loading_model", "encoding_prompt", "decoding_vae"):

                        sys.stderr.write(f"\r\033[36m[amv-diffusion]\033[0m [{info.phase}] Processing...\033[K")

                        sys.stderr.flush()

                    elif info.phase == "complete":

                        sys.stderr.write(f"\r\033[32m[amv-diffusion]\033[0m Complete! Image saved in {info.elapsed_seconds:.1f}s\033[K\n")

                        sys.stderr.flush()

                if progress_file:

                    try:

                        tmp_pf = str(progress_file) + ".tmp"

                        with open(tmp_pf, "w", encoding="utf-8") as f:

                            json.dump(info.to_dict(), f)

                        os.replace(tmp_pf, str(progress_file))

                    except Exception as _pf_err:

                        report_once("progress_file", _pf_err)



            notify_progress(ProgressInfo(phase="init", raw_message="Engine launched"))



            def _process_segment(cleaned: str):

                nonlocal cached_gpu_busy, last_gpu_query

                if len(init_logs) < 50 or "ggml_vulkan" in cleaned or "error" in cleaned.lower() or "failed" in cleaned.lower():

                    init_logs.append(cleaned)

                recent_logs.append(cleaned)



                lower_seg = cleaned.lower()

                if "loading" in lower_seg or "load model" in lower_seg:

                    notify_progress(ProgressInfo(phase="loading_model", raw_message=cleaned))

                elif "prompt" in lower_seg or "llm" in lower_seg or "clip" in lower_seg or "tokenizer" in lower_seg:

                    notify_progress(ProgressInfo(phase="encoding_prompt", raw_message=cleaned))

                elif "decoding" in lower_seg or "vae" in lower_seg or "taesd" in lower_seg:

                    notify_progress(ProgressInfo(phase="decoding_vae", raw_message=cleaned))



                m = PROGRESS_RE.search(cleaned)

                if m:

                    cur_step = int(m.group(1))

                    tot_steps = int(m.group(2))

                    speed_val = float(m.group(3)) if m.group(3) else None

                    unit = m.group(4) if m.group(4) else None

                    speed_s = None

                    if unit == "s/it":

                        speed_s = speed_val

                    elif unit == "it/s" and speed_val and speed_val > 0:

                        speed_s = 1.0 / speed_val

                    eta_s = round((tot_steps - cur_step) * speed_s, 1) if speed_s is not None else None

                    pct = round((cur_step / tot_steps) * 100.0, 1) if tot_steps > 0 else 0.0



                    now = time.time()

                    if now - last_gpu_query > 1.0:

                        cached_gpu_busy = _read_sys_gpu_busy()

                        last_gpu_query = now



                    rss_mb = _read_process_rss_mb(pid) if pid else None



                    info = ProgressInfo(

                        phase="sampling",

                        step=cur_step,

                        total_steps=tot_steps,

                        percent=pct,

                        eta_seconds=eta_s,

                        speed_s_per_it=speed_s,

                        gpu_busy=cached_gpu_busy,

                        rss_mb=rss_mb,

                        raw_message=cleaned,

                        elapsed_seconds=round(time.time() - start_time, 2),

                    )

                    notify_progress(info)

                    if duty_controller.enabled:

                        duty_controller.on_step(cur_step, proc_pid=pid)

                else:

                    if not progress and not json_progress:

                        if "step" in lower_seg or "%" in lower_seg or "sampling" in lower_seg:

                            print(f"  > {cleaned}")

                        else:

                            logger.debug("sd-cli: %s", cleaned)



            # Stream real-time progress using unbuffered chunk reading to support '\r' updates

            if process.stdout:

                remainder = ""

                try:

                    if hasattr(process.stdout, "read1") or hasattr(process.stdout, "read"):

                        while True:

                            if _cancel_event and _cancel_event.is_set():

                                _safe_kill_process(process)

                                raise TermuxDiffusionError("Inference cancelled by caller.")



                            chunk = process.stdout.read1(4096) if hasattr(process.stdout, "read1") else process.stdout.read(4096)

                            if not chunk:

                                break

                            if isinstance(chunk, bytes):

                                text = remainder + chunk.decode("utf-8", errors="replace")

                            else:

                                text = remainder + str(chunk)



                            lines = re.split(r'[\r\n]+', text)

                            remainder = lines.pop()



                            for segment in lines:

                                cleaned = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', segment).strip()

                                if cleaned:

                                    _process_segment(cleaned)



                        if remainder.strip():

                            cleaned = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', remainder).strip()

                            if cleaned:

                                _process_segment(cleaned)

                    else:

                        for line in process.stdout:

                            if _cancel_event and _cancel_event.is_set():

                                _safe_kill_process(process)

                                raise TermuxDiffusionError("Inference cancelled by caller.")

                            line_str = str(line).strip()

                            if line_str:

                                cleaned = re.sub(r'\x1b\[[0-9;]*[a-zA-Z]', '', line_str).strip()

                                if cleaned:

                                    _process_segment(cleaned)

                finally:

                    try:

                        if hasattr(process.stdout, "close"):

                            process.stdout.close()

                    except OSError as _close_err:

                        logger.debug("[amv-diffusion] stdout.close() OSError: %s", _close_err)



            process.wait()
            if timed_out.is_set():
                raise InferenceTimeoutError(f"Diffusion generation timed out after {timeout} seconds")

            all_critical_logs = init_logs + list(recent_logs)

            if (strict_vulkan or device_mode in ("vulkan", "gpu")) and any("ggml_vulkan: No devices found" in l for l in all_critical_logs):

                raise TermuxDiffusionError(

                    "Strict Vulkan execution mode requested (--strict-vulkan or device='vulkan'), but Vulkan physical device discovery failed: 'ggml_vulkan: No devices found'."

                )

            if process.returncode != 0:

                failure = _describe_engine_failure(process.returncode, all_critical_logs)

                if device_mode == "auto" and effective_device != "cpu" and not strict_vulkan:

                    note = (
                        f"The GPU ({effective_device}) failed, so this image is made on the CPU, which is slower. "
                        f"Use device='{effective_device}' to stop instead. {failure}"
                    )

                    logger.warning(note)

                    cpu_result = generate(**{**call_args, "device": "cpu", "seed": seed})

                    cpu_result.warnings.insert(0, note)

                    return cpu_result

                raise TermuxDiffusionError(failure)

            else:

                total_elapsed = round(time.time() - start_time, 2)

                notify_progress(ProgressInfo(

                    phase="complete",

                    step=steps or 1,

                    total_steps=steps or 1,

                    percent=100.0,

                    output_path=str(out_path),

                    elapsed_seconds=total_elapsed,

                    raw_message=f"Generation completed in {total_elapsed}s",

                ))

        except KeyboardInterrupt:

            _safe_kill_process(process)

            print("\n[amv-diffusion] Inference interrupted by user. Child processes terminated safely.")

            raise

        except Exception:

            _safe_kill_process(process)

            raise

        finally:
            if watchdog is not None:
                watchdog.cancel()



    elapsed = time.time() - start_time

    if not _is_image_file(out_path):

        errors = _engine_error_lines(all_critical_logs)

        raise TermuxDiffusionError(
            f"Engine finished but wrote no usable image at: {out_path}" + (f". Engine: {errors[0]}" if errors else "")
        )



    logger.info("Generation completed in %.2fs -> %s", elapsed, out_path)

    print(f"[amv-diffusion] Artifact generated in {elapsed:.2f}s -> {out_path}")



    # 6.5 Mobile FaceDetailer: Auto-detect, Crop, Refine with Local Img2Img, and Seamless Blend

    faces_detailed: Optional[bool] = None

    if detail_faces:

        face_report: Dict[str, Any] = {}

        try:

            from .detailer import describe_face_report, refine_face_regions

            logger.info("[amv-diffusion] Running Mobile FaceDetailer stage...")

            print("[amv-diffusion] Running Mobile FaceDetailer stage...")

            refine_face_regions(

                image_path=out_path,

                generator_func=generate,

                prompt=prompt,

                output_path=out_path,

                strength=detailer_strength,

                steps=detailer_steps,

                padding_factor=detailer_padding,

                device=device,

                model=model,

                generator_kwargs={

                    "vae_tiling": vae_tiling,

                    "schedule": schedule,

                    "sampling_method": sampling_method,

                    "taesd": taesd,

                    "mmap": mmap,

                    "max_vram": max_vram,

                    "stream_layers": stream_layers,

                    "params_backend": params_backend,

                    "low_ram_guard": False,

                },

                report=face_report,

            )

            problem = describe_face_report(face_report)

        except Exception as fd_err:

            problem = f"Faces were not refined; the image is unchanged. {type(fd_err).__name__}: {fd_err}"

        faces_detailed = problem is None

        if problem:

            logger.warning("[amv-diffusion] %s", problem)

            warnings_found.append(problem)



    # 7. Android Gallery MediaStore Sync (Galaxy Gallery visibility)

    gallery_path = None

    if export_gallery:

        try:

            gallery_path = export_to_android_gallery(out_path)

            if gallery_path is not None:

                print(f"[amv-diffusion] Synchronized to Android MediaStore: {gallery_path}")

        except Exception as e:

            logger.warning("Could not export to Android gallery: %s", e)



    return GenerationResult(

        path=out_path,

        gallery_path=gallery_path,

        prompt=prompt,

        negative_prompt=negative_prompt,

        model=model,

        device=effective_device,

        steps=steps,

        cfg_scale=cfg_scale,

        width=width,

        height=height,

        seed=seed,

        elapsed_sec=elapsed,

        sampling_method=effective_sampler,

        schedule=effective_schedule,

        vae_tiling=vae_tiling,

        init_img=effective_init_path,

        strength=effective_strength,

        lora_dir=effective_lora_path,

        clip_skip=effective_clip_skip,

        control_net=effective_cnet_path,

        control_image=effective_cimg_path,

        control_strength=effective_cstrength,

        taesd=effective_taesd_path,

        rpc=effective_rpc if isinstance(effective_rpc, str) else (",".join(cluster_nodes) if cluster_nodes else None),

        tensor_split=tensor_split,

        cluster_rpc_servers=cluster_nodes if cluster_nodes else (parse_cluster_rpc_spec(effective_rpc) if effective_rpc else None),

        cluster_split_mode=effective_split_mode,

        cluster_tensor_split=cluster_tensor_split or tensor_split,

        cluster_vram_budget=effective_max_vram,

        extra_args=all_forwarded if all_forwarded else None,

        isolated_stages=isolate_text_encoder or sequential_stages,

        faces_detailed=faces_detailed,

        warnings=warnings_found,

    )





async def async_generate(*args, **kwargs) -> GenerationResult:

    """Asynchronous wrapper for generate() with real cancellation propagation to child process."""

    cancel_event = threading.Event()

    proc_holder = []

    kwargs["_cancel_event"] = cancel_event

    kwargs["_proc_holder"] = proc_holder

    loop = asyncio.get_running_loop()

    task = loop.run_in_executor(None, lambda: generate(*args, **kwargs))

    try:

        return await task

    except asyncio.CancelledError:

        cancel_event.set()

        if proc_holder:

            _safe_kill_process(proc_holder[-1])  # The last one runs: a GPU engine that failed is followed by a CPU engine.

        raise





def generate_stream(

    prompt: str,

    **kwargs

) -> Generator[ProgressInfo, None, GenerationResult]:

    """Generator streaming interface for diffusion image generation.

    Yields ProgressInfo objects in real time, and returns GenerationResult upon completion.

    """

    progress_queue: queue.Queue = queue.Queue()

    done_event = threading.Event()

    result_container = []

    exc_container = []



    def _cb(info: ProgressInfo):

        progress_queue.put(info)



    kwargs["progress_callback"] = _cb



    def _worker():

        try:

            res = generate(prompt, **kwargs)

            result_container.append(res)

        except Exception as e:

            exc_container.append(e)

        finally:

            done_event.set()



    t = threading.Thread(target=_worker, daemon=True)

    t.start()



    while not done_event.is_set() or not progress_queue.empty():

        try:

            info = progress_queue.get(timeout=0.05)

            yield info

        except queue.Empty:

            continue



    if exc_container:

        raise exc_container[0]



    return result_container[0] if result_container else None



