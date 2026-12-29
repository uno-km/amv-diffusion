# Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
# SPDX-License-Identifier: Apache-2.0 OR Commercial-License
"""Self-test of the engine: start of the binary, GPU probe, and a calculation on the GPU where that is possible."""

import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .exceptions import TermuxDiffusionError

logger = logging.getLogger("amv_diffusion.selftest")


@dataclass
class SelfTestResult:
    stage1_load_passed: bool = False
    stage2_probe_passed: bool = False
    stage3_compute_passed: Optional[bool] = None  # None = not tested; the reason is in stage3_note
    stage3_note: str = ""
    backend: str = "cpu"
    error_code: Optional[str] = None
    error_message: str = ""


def check_dynamic_library_dependencies(binary_path: Path) -> Tuple[bool, List[str]]:
    """Check if binary depends on libvulkan.so or libOpenCL.so using readelf if available."""
    readelf_bin = shutil.which("readelf")
    if not readelf_bin:
        return True, []

    try:
        res = subprocess.run(
            [readelf_bin, "-d", str(binary_path)],
            capture_output=True,
            text=True,
            timeout=5.0
        )
        if res.returncode == 0:
            lines = res.stdout.splitlines()
            deps = []
            for line in lines:
                if "NEEDED" in line:
                    deps.append(line.strip())
            return True, deps
    except Exception as e:
        logger.debug("readelf dependency check skipped: %s", e)

    return True, []


_SELF_TEST_CACHE: Dict[Tuple[str, str], SelfTestResult] = {}

# Stages of the amv-runtime doctor that calculate on the GPU and compare the numbers.
_COMPUTE_STAGES = (9, 10)


def _compute_stage(report: Any) -> Tuple[Optional[bool], str]:
    """Outcome of the matrix multiplication that amv-runtime runs on the GPU: passed, failed, or None = not run."""
    stages = [s for s in getattr(report, "stages", None) or [] if s.stage_id in _COMPUTE_STAGES]
    for stage in stages:
        if stage.result == "FAIL":
            return False, f"{stage.stage_name}: {stage.detail_message}"
    if len(stages) == len(_COMPUTE_STAGES) and all(s.result == "PASS" for s in stages):
        return True, stages[-1].detail_message
    return None, stages[0].detail_message if stages else "amv-runtime reported no calculation on the GPU"


def run_binary_self_test(
    binary_path: Path,
    expected_backend: str = "vulkan",
    timeout_sec: float = 10.0
) -> SelfTestResult:
    """Run the self-test of an engine binary once per process.

    Stage 1 starts the binary, stage 2 looks for the GPU, and stage 3 calculates on the GPU through
    amv-runtime. The engine binary itself has no calculation test, so stage 3 of the CPU is not tested.
    """
    cache_key = (str(binary_path.resolve()), expected_backend)
    if cache_key in _SELF_TEST_CACHE:
        return _SELF_TEST_CACHE[cache_key]

    result = SelfTestResult(backend=expected_backend)

    if not (binary_path.is_file() and os.access(binary_path, os.X_OK)):
        result.error_code = "E_BINARY_NOT_EXECUTABLE"
        result.error_message = f"Binary {binary_path} does not exist or is not executable."
        return result

    # Build environment with clean Termux companion library search paths
    from .platform import get_clean_execution_env
    env = get_clean_execution_env(backend=expected_backend)

    # --------------------------------------------------------------------------
    # Stage 1: Load Test (sd-cli --help)
    # Verifies Bionic dynamic linker, glibc/bionic ABI, no SIGILL, valid executable.
    # --------------------------------------------------------------------------
    print(f"[amv-diffusion] Stage 1 Self-Test: Verifying binary load ({binary_path.name} --help)...")
    try:
        res = subprocess.run(
            [str(binary_path), "--help"],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env=env
        )
        if res.returncode == 0 or "Usage:" in res.stdout or "stable-diffusion" in res.stdout:
            result.stage1_load_passed = True
        else:
            result.error_code = "E_DYNAMIC_LINKER"
            result.error_message = f"Stage 1 failed with exit code {res.returncode}: {res.stderr.strip()}"
            return result
    except subprocess.TimeoutExpired:
        result.error_code = "E_LOAD_TIMEOUT"
        result.error_message = f"Stage 1 binary load timed out after {timeout_sec}s."
        return result
    except Exception as exc:
        result.error_code = "E_ILLEGAL_INSTRUCTION"
        result.error_message = f"Stage 1 execution failed (possible SIGILL or ABI mismatch): {exc}"
        return result

    # --------------------------------------------------------------------------
    # Stage 2 & 3: Backend Probe & Compute Queue Test (Real Hardware Probe)
    # --------------------------------------------------------------------------
    if expected_backend == "cpu":
        has_readelf, deps = check_dynamic_library_dependencies(binary_path)
        vulkan_deps = [d for d in deps if "libvulkan.so" in d or "libOpenCL.so" in d]
        if vulkan_deps:
            logger.warning("CPU binary has unwanted GPU library linkage: %s", vulkan_deps)
        result.stage2_probe_passed = True
        result.stage3_note = "The engine has no calculation test without a model."
        _SELF_TEST_CACHE[cache_key] = result
        return result

    # [수정] Vulkan 백엔드 실측 검증: amv-runtime 연동 및 Native Binary Probe
    print(f"[amv-diffusion] Stage 2 Self-Test: Vulkan runtime validation ({binary_path.name})...")
    try:
        # 1. Native Binary Device List Probe (Ground Truth ABI check)
        vk_device_found = False
        dev_name = None
        try:
            probe_proc = subprocess.run(
                [str(binary_path), "--list-devices"],
                capture_output=True,
                text=True,
                timeout=5
            )
            probe_out = probe_proc.stdout + probe_proc.stderr
            if "Vulkan0" in probe_out or "Found 1 Vulkan devices" in probe_out or "Found" in probe_out and "Vulkan" in probe_out:
                vk_device_found = True
                for line in probe_out.splitlines():
                    if "Vulkan0" in line:
                        parts = line.split("\t")
                        if len(parts) >= 2:
                            dev_name = parts[1].strip()
                        break
        except Exception as e:
            logger.debug("Native binary --list-devices probe exception: %s", e)

        # 2. amv-runtime Doctor verification
        doctor_passed = False
        try:
            from ameva_runtime import vulkan as avr
            rep = avr.Doctor().run_self_test(verbose=False)
            if rep.passed_stages >= 6 or rep.recommended_backend in ("vulkan", "vulkan_driver_only") or rep.overall_success:
                doctor_passed = True
                dev_name = dev_name or rep.device_name
            result.stage3_compute_passed, result.stage3_note = _compute_stage(rep)
        except Exception as e:
            result.stage3_note = f"amv-runtime is not usable: {type(e).__name__}: {e}"

        if vk_device_found or doctor_passed:
            result.stage2_probe_passed = True
            detected_label = dev_name or 'name unknown'
            print(f"[amv-diffusion] Stage 2 Self-Test: Vulkan device found ({detected_label}).")
            outcome = {True: "passed", False: "FAILED", None: "skipped"}[result.stage3_compute_passed]
            print(f"[amv-diffusion] Stage 3 Self-Test: calculation on the GPU {outcome}. {result.stage3_note}")
            if result.stage3_compute_passed is False:
                result.error_code = "E_VULKAN_COMPUTE_FAILED"
                result.error_message = f"The GPU calculated wrong or not at all: {result.stage3_note}"
        else:
            result.stage2_probe_passed = False
            result.error_code = "E_VULKAN_PROBE_FAILED"
            result.error_message = "Vulkan ICD loader or hardware compute queue is unavailable on this device."
    except Exception as exc:
        result.stage2_probe_passed = False
        result.error_code = "E_VULKAN_EXCEPTION"
        result.error_message = f"Vulkan probe exception: {exc}"

    _SELF_TEST_CACHE[cache_key] = result
    return result
