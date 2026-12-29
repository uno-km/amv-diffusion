/**
 * Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 OR Commercial-License
 */
/**
 * amv-diffusion: Production On-Device AI Image Generation for Android Termux & Samsung Galaxy
 * Dual-Engine (Node.js & TypeScript) Native Module with Vulkan/OpenCL & NPU/TPU Hardware Acceleration
 */

'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawn, spawnSync } = require('child_process');
const { EventEmitter } = require('events');
const https = require('https');
const crypto = require('crypto');
const { version: PACKAGE_VERSION } = require('./package.json');

const DEFAULT_PRESETS = {
  'z-image-turbo': {
    repo_id: 'leejet/Z-Image-Turbo-GGUF',
    filename: 'z_image_turbo-Q2_K.gguf',
    alias: 'z_image_turbo.gguf',
    description: 'Z-Image Turbo 6B DiT (Q2_K) - Cutting-edge 4-8 step fast Diffusion Transformer',
    size_mb: 2410,
    default_steps: 8,
    default_cfg: 1.0,
    default_sampler: 'euler',
    default_device: 'vulkan',
    default_vae_tiling: true,
    is_dit: true,
    arch: 'dit',
    default_llm: 'unsloth/Qwen3-4B-Instruct-2507-GGUF/Qwen3-4B-Instruct-2507-Q2_K.gguf',
    default_vae: 'z_image_ae.safetensors',
    default_taesd: 'taef1.safetensors',
    default_vae_format: 'flux'
  },
  'z-image': {
    alias: 'z-image-turbo'
  },
  'turbo-6b': {
    alias: 'z-image-turbo'
  },
  taef1: {
    repo_id: 'madebyollin/taef1',
    filename: 'diffusion_pytorch_model.safetensors',
    alias: 'taef1.safetensors',
    description: 'Tiny AutoEncoder for FLUX.1 and Z-Image Turbo',
    size_mb: 10
  },
  'z-image-vae': {
    repo_id: 'Comfy-Org/z_image_turbo',
    filename: 'split_files/vae/ae.safetensors',
    alias: 'z_image_ae.safetensors',
    description: 'FLUX / Z-Image VAE decoder',
    size_mb: 320
  },
  realistic: {
    repo_id: 'second-state/Realistic_Vision_V6.0_B1-GGUF',
    filename: 'realisticVisionV60B1_v51HyperVAE-Q4_k.gguf',
    alias: 'realistic.gguf',
    description: 'Realistic Vision V6.0 B1 (Q4_K) - Full SD1.5 photorealistic portraits (Needs 20-25 steps, CFG 7.0, DPM2 Karras)',
    size_mb: 1547,
    default_steps: 20,
    default_cfg: 7.0
  },
  speed: {
    repo_id: 'gpustack/stable-diffusion-v1-5-GGUF',
    filename: 'stable-diffusion-v1-5-Q4_1.gguf',
    alias: 'lightning.gguf',
    description: 'Stable Diffusion 1.5 Base (Q4_1) - General-purpose base model (Needs 15-20 steps, CFG 6.0)',
    size_mb: 1682,
    default_steps: 20,
    default_cfg: 6.0
  },
  sdxs: {
    repo_id: 'concedo/sdxs-512-tinySDdistilled-GGUF',
    filename: 'sdxs-512-tinySDdistilled_Q8_0.gguf',
    alias: 'sdxs.gguf',
    description: 'SDXS 512 Tiny SD Distilled (Q8_0) - Ultra-lightweight 1-2 step distilled model (CFG 1.0, Euler A)',
    size_mb: 651,
    default_steps: 2,
    default_cfg: 1.0
  },
  turbo: {
    repo_id: 'second-state/stable-diffusion-v1-5-GGUF',
    filename: 'stable-diffusion-v1-5-pruned-emaonly-Q4_0.gguf',
    alias: 'turbo.gguf',
    description: 'Stable Diffusion 1.5 Pruned (Q4_0) - High-efficiency SD1.5 base model (Needs 15-20 steps, CFG 6.0)',
    size_mb: 1494,
    default_steps: 20,
    default_cfg: 6.0
  },
  anime: {
    repo_id: 'haven-ai-companion/dreamshaper8-lcm-gguf',
    filename: 'DreamShaper8_LCM_q4_0.gguf',
    alias: 'anime.gguf',
    description: 'DreamShaper 8 LCM (Q4_0) - Fast 4-8 step LCM stylized anime & illustration art (CFG 1.5, LCM)',
    size_mb: 1550,
    default_steps: 6,
    default_cfg: 1.5
  }
};

const customRegistry = {};
let activeCacheDir = null;

// GGUF Magic Header
const GGUF_MAGIC = Buffer.from('GGUF');

function isAndroidTermux() {
  if (process.env.TERMUX_VERSION || process.env.TERMUX_APP_PID) return true;
  if (fs.existsSync('/data/data/com.termux')) return true;
  if (fs.existsSync('/data/data/com.termux/files/usr/bin/pkg')) return true;
  return false;
}

function isArm64() {
  const arch = os.arch().toLowerCase();
  return arch === 'arm64' || arch === 'aarch64';
}

function validateGgufFile(filePath) {
  try {
    const resolved = path.resolve(filePath);
    if (!fs.existsSync(resolved)) return false;
    const stat = fs.statSync(resolved);
    if (stat.size < 8) return false;
    const fd = fs.openSync(resolved, 'r');
    const buf = Buffer.alloc(8);
    fs.readSync(fd, buf, 0, 8, 0);
    fs.closeSync(fd);
    if (!buf.subarray(0, 4).equals(GGUF_MAGIC)) return false;
    const version = buf.readUInt32LE(4);
    return version >= 1 && version <= 3;
  } catch (_) {
    return false;
  }
}

function isExecutable(filePath) {
  try {
    if (!fs.existsSync(filePath)) return false;
    if (process.platform === 'win32') return true;
    fs.accessSync(filePath, fs.constants.X_OK);
    return true;
  } catch (_) {
    return false;
  }
}

function atomicReplaceFileSync(sourcePath, destPath) {
  try {
    fs.renameSync(sourcePath, destPath);
  } catch (err) {
    if (err.code === 'EEXIST' || err.code === 'EPERM' || err.code === 'EBUSY') {
      try {
        if (fs.existsSync(destPath)) {
          fs.unlinkSync(destPath);
        }
      } catch (_) {}
      try {
        fs.renameSync(sourcePath, destPath);
        return;
      } catch (_) {}
    }
    // Fallback for cross-device or persistent permission locks (EXDEV / EACCES)
    fs.copyFileSync(sourcePath, destPath);
    try {
      fs.unlinkSync(sourcePath);
    } catch (_) {}
  }
}

// ------------------------------------------------------------------------------
// Hardware Detection Module (Node.js Parity for GPU, NPU, TPU, CPU)
// ------------------------------------------------------------------------------

const VULKAN_LIB_PATHS = [
  '/system/lib64/libvulkan.so',
  '/system/lib/libvulkan.so',
  '/vendor/lib64/libvulkan.so',
  '/vendor/lib/libvulkan.so'
];

const OPENCL_LIB_PATHS = [
  '/vendor/lib64/libOpenCL.so',
  '/system/lib64/libOpenCL.so',
  '/system/vendor/lib64/libOpenCL.so',
  '/vendor/lib/libOpenCL.so',
  '/system/lib/libOpenCL.so',
  '/vendor/lib64/egl/libGLES_mali.so',
  '/system/vendor/lib64/egl/libGLES_mali.so'
];

const NPU_DRIVER_SEARCH_PATHS = [
  '/vendor/lib64/libQnnHtp.so',
  '/vendor/lib64/libQnnHtpV75.so',
  '/vendor/lib64/libQnnHtpV73.so',
  '/vendor/lib64/libqnn-htp.so',
  '/vendor/lib64/libQnnSystem.so',
  '/vendor/dsp/cdsp/libqnn_htp.so',
  '/vendor/lib64/libenn_public_api.so',
  '/vendor/lib64/libeden_nn.so',
  '/vendor/lib64/libenn_engine.so',
  '/vendor/lib64/libedgetpu.so',
  '/vendor/lib64/libtflite_edgetpu.so',
  '/system/lib64/libneuralnetworks.so',
  '/apex/com.android.neuralnetworks/lib64/libneuralnetworks.so'
];

function probeFirstExistingLib(paths) {
  for (const p of paths) {
    if (fs.existsSync(p)) {
      try {
        if (fs.statSync(p).size >= 1024) return p;
      } catch (err) {
        if (err.code === 'EACCES' || err.code === 'EPERM') {
          console.warn(`[amv-diffusion] Notice: Library found at '${p}' but read access was denied (${err.code}).`);
        }
      }
    }
  }
  return null;
}

function readCpuinfoFeatures() {
  if (!fs.existsSync('/proc/cpuinfo')) return [];
  try {
    const text = fs.readFileSync('/proc/cpuinfo', 'utf-8');
    for (const line of text.split('\n')) {
      if (line.toLowerCase().startsWith('features')) {
        const parts = line.split(':');
        if (parts.length >= 2) {
          return parts[1].trim().split(/\s+/);
        }
      }
    }
  } catch (err) {
    // Debug logging for cpuinfo parsing failures
    if (process.env.DEBUG) {
      console.debug('[amv-diffusion] Note: Could not parse /proc/cpuinfo:', err.message);
    }
  }
  return [];
}

function getAndroidProp(key) {
  try {
    const res = spawnSync('getprop', [key], { encoding: 'utf-8', timeout: 2000 });
    if (res.status === 0 && res.stdout.trim() && res.stdout.trim() !== 'unknown') {
      return res.stdout.trim();
    }
  } catch (err) {
    if (process.env.DEBUG) {
      console.debug(`[amv-diffusion] getprop '${key}' note:`, err.message);
    }
  }
  return null;
}

function detectNpuCapabilities() {
  const socName = (
    getAndroidProp('ro.hardware.chipname') ||
    getAndroidProp('ro.board.platform') ||
    getAndroidProp('ro.hardware') ||
    getAndroidProp('ro.product.board') ||
    'unknown'
  ).toLowerCase();

  const brand = (
    getAndroidProp('ro.product.brand') ||
    getAndroidProp('ro.product.manufacturer') ||
    'unknown'
  ).toLowerCase();

  const driver = probeFirstExistingLib(NPU_DRIVER_SEARCH_PATHS);

  // 1. Qualcomm Snapdragon Hexagon NPU
  if (
    socName.includes('sm8') ||
    socName.includes('sm7') ||
    socName.includes('qcom') ||
    socName.includes('snapdragon') ||
    (driver && driver.toLowerCase().includes('qnn'))
  ) {
    const is8Gen3 = socName.includes('sm8650');
    const is8Gen2 = socName.includes('sm8550');
    const is8Gen1 = socName.includes('sm8450') || socName.includes('sm8475');

    const tops = is8Gen3 ? 45.0 : is8Gen2 ? 34.0 : is8Gen1 ? 27.0 : 15.0;
    const arch = is8Gen3 ? 'Hexagon v75' : is8Gen2 ? 'Hexagon v73' : 'Hexagon v69';

    const hasDriver = driver !== null;
    return {
      available: hasDriver,
      vendor: 'Qualcomm',
      dspArchitecture: arch,
      topsRating: hasDriver ? tops : 0.0,
      supportedPrecisions: hasDriver ? ['INT8', 'INT16', 'FP16'] : [],
      driverLibrary: driver,
      recommendedDelegate: hasDriver ? 'qnn_htp' : null
    };
  }

  // 2. Samsung Exynos NPU
  if (
    socName.includes('s5e') ||
    socName.includes('exynos') ||
    brand.includes('samsung') ||
    (driver && driver.toLowerCase().includes('eden'))
  ) {
    const is2400 = socName.includes('9945') || socName.includes('s5e9945');
    const is2200 = socName.includes('9925') || socName.includes('s5e9925');
    const is1380 = socName.includes('8835') || socName.includes('s5e8835');

    const tops = is2400 ? 44.0 : is2200 ? 25.0 : is1380 ? 4.9 : 10.0;
    const arch = is2400 ? 'Samsung NPU v4' : is2200 ? 'Samsung NPU v3' : 'Samsung NPU Lite';

    const hasDriver = driver !== null;
    return {
      available: hasDriver,
      vendor: 'Samsung',
      dspArchitecture: arch,
      topsRating: hasDriver ? tops : 0.0,
      supportedPrecisions: hasDriver ? ['INT8', 'FP16'] : [],
      driverLibrary: driver,
      recommendedDelegate: hasDriver ? 'samsung_eden' : null
    };
  }

  // 3. Google Tensor TPU
  if (
    socName.includes('tensor') ||
    socName.includes('gs101') ||
    socName.includes('gs201') ||
    socName.includes('zuma') ||
    brand.includes('google')
  ) {
    const isG3 = socName.includes('zuma');
    const isG2 = socName.includes('gs201');

    const hasDriver = driver !== null;
    return {
      available: hasDriver,
      vendor: 'Google',
      dspArchitecture: isG3 ? 'EdgeTPU v3' : isG2 ? 'EdgeTPU v2' : 'EdgeTPU v1',
      topsRating: hasDriver ? (isG3 ? 35.0 : 20.0) : 0.0,
      supportedPrecisions: hasDriver ? ['INT8', 'INT16'] : [],
      driverLibrary: driver,
      recommendedDelegate: hasDriver ? 'google_edgetpu' : null
    };
  }

  // 4. Generic NNAPI
  if (driver && driver.includes('neuralnetworks')) {
    return {
      available: true,
      vendor: 'Generic',
      dspArchitecture: 'Android NNAPI HAL',
      topsRating: 5.0,
      supportedPrecisions: ['INT8', 'FP16'],
      driverLibrary: driver,
      recommendedDelegate: 'android_nnapi'
    };
  }

  return {
    available: false,
    vendor: 'Unknown',
    dspArchitecture: 'None',
    topsRating: 0.0,
    supportedPrecisions: [],
    driverLibrary: null,
    recommendedDelegate: 'cpu'
  };
}

function detectHardwareProfile() {
  const isTermux = isAndroidTermux();
  const cpuFeatures = readCpuinfoFeatures();
  const cpuCores = os.cpus().length || 1;
  const cpuArch = os.arch().toLowerCase();

  const hasDotprod = cpuFeatures.includes('asimddp');
  const hasFp16 = cpuFeatures.includes('fphp') || cpuFeatures.includes('asimdhp');
  const hasI8mm = cpuFeatures.includes('i8mm');
  const hasSve = cpuFeatures.includes('sve') || cpuFeatures.includes('sve2');

  const socName = (
    getAndroidProp('ro.hardware.chipname') ||
    getAndroidProp('ro.board.platform') ||
    getAndroidProp('ro.hardware') ||
    getAndroidProp('ro.product.board') ||
    'Unknown'
  );

  const gpuName = (
    getAndroidProp('ro.hardware.egl') ||
    getAndroidProp('ro.hardware.vulkan') ||
    'Unknown'
  );

  // Probe Vulkan
  let vulkanAvailable = false;
  let vulkanLibPath = null;
  for (const p of VULKAN_LIB_PATHS) {
    if (fs.existsSync(p)) {
      try {
        const sz = fs.statSync(p).size;
        if (sz >= 1024) {
          vulkanAvailable = true;
          vulkanLibPath = p;
          break;
        }
      } catch (err) {
        if (err.code === 'EACCES' || err.code === 'EPERM') {
          console.warn(`[amv-diffusion] Notice: Vulkan library found at '${p}' but read access was denied (${err.code}).`);
        }
      }
    }
  }

  // Probe OpenCL
  let openclAvailable = false;
  let openclLibPath = null;
  for (const p of OPENCL_LIB_PATHS) {
    if (fs.existsSync(p)) {
      try {
        const sz = fs.statSync(p).size;
        if (sz >= 1024) {
          openclAvailable = true;
          openclLibPath = p;
          break;
        }
      } catch (err) {
        if (err.code === 'EACCES' || err.code === 'EPERM') {
          console.warn(`[amv-diffusion] Notice: OpenCL library found at '${p}' but read access was denied (${err.code}).`);
        }
      }
    }
  }

  const npuProfile = detectNpuCapabilities();

  let recommendedBackend = 'cpu';
  let recommendedNgl = 0;

  if (vulkanAvailable) {
    recommendedBackend = 'vulkan';
    recommendedNgl = 99;
  } else if (openclAvailable) {
    recommendedBackend = 'opencl';
    recommendedNgl = 32;
  }

  const prefix = process.env.PREFIX || '/data/data/com.termux/files/usr';
  const cmakeExtraFlags = [];
  if (vulkanAvailable && vulkanLibPath) {
    cmakeExtraFlags.push('-DSD_VULKAN=ON');
    cmakeExtraFlags.push(`-DVulkan_LIBRARY=${vulkanLibPath}`);
    cmakeExtraFlags.push(`-DVulkan_INCLUDE_DIR=${prefix}/include`);
    cmakeExtraFlags.push('-DCMAKE_EXE_LINKER_FLAGS=-L/system/lib64 -Wl,-rpath,/system/lib64 -L/vendor/lib64 -Wl,-rpath,/vendor/lib64');
  } else if (openclAvailable && openclLibPath) {
    cmakeExtraFlags.push('-DSD_OPENCL=ON');
    cmakeExtraFlags.push(`-DOpenCL_LIBRARY=${openclLibPath}`);
    cmakeExtraFlags.push(`-DOpenCL_INCLUDE_DIR=${prefix}/include`);
    cmakeExtraFlags.push('-DCMAKE_EXE_LINKER_FLAGS=-L/vendor/lib64 -Wl,-rpath,/vendor/lib64 -L/system/lib64 -Wl,-rpath,/system/lib64');
  }

  const marchParts = ['armv8-a'];
  if (cpuArch === 'arm64' || cpuArch === 'aarch64') {
    marchParts[0] = 'armv8.2-a';
    if (hasDotprod) marchParts.push('dotprod');
    if (hasFp16) marchParts.push('fp16');
    if (hasI8mm) marchParts.push('i8mm');
  }

  if (marchParts.length > 1) {
    const marchStr = marchParts.join('+');
    cmakeExtraFlags.push(`-DCMAKE_C_FLAGS=-O3 -march=${marchStr} -D_GNU_SOURCE`);
    cmakeExtraFlags.push(`-DCMAKE_CXX_FLAGS=-O3 -march=${marchStr} -D_GNU_SOURCE`);
  } else {
    cmakeExtraFlags.push('-DCMAKE_C_FLAGS=-O3 -D_GNU_SOURCE');
    cmakeExtraFlags.push('-DCMAKE_CXX_FLAGS=-O3 -D_GNU_SOURCE');
  }

  return {
    cpuArch,
    cpuCores,
    hasDotprod,
    hasFp16,
    hasI8mm,
    hasSve,
    socName,
    gpuName,
    vulkanAvailable,
    vulkanLibPath,
    openclAvailable,
    openclLibPath,
    npuProfile,
    recommendedBackend,
    recommendedNgl,
    cmakeExtraFlags
  };
}

function _resolveAmevaRuntime() {
  try {
    return require('amv-runtime');
  } catch (_) {
    try {
      return require('@ameva/runtime'); // 2.8.1 and earlier
    } catch (__) {
      return null;
    }
  }
}

function isAdreno650OrUnsupported(profile) {
  const soc = ((profile && profile.socName) || getAndroidProp('ro.soc.model') || getAndroidProp('ro.board.platform') || '').toLowerCase();
  const gpu = ((profile && profile.gpuName) || getAndroidProp('ro.hardware.egl') || getAndroidProp('ro.hardware.vulkan') || '').toLowerCase();
  const devModel = (getAndroidProp('ro.product.model') || getAndroidProp('ro.product.device') || '').toLowerCase();

  if (gpu.includes('650') || gpu.includes('640') || gpu.includes('630') || gpu.includes('620') || gpu.includes('618')) {
    return true;
  }
  if (soc.includes('sm8250') || soc.includes('sm8150') || soc.includes('kona')) {
    return true;
  }
  if (devModel.includes('g981') || devModel.includes('g986') || devModel.includes('g988') || devModel.includes('g781') || devModel.includes('r8q') || devModel.includes('hub1')) {
    return true;
  }
  return false;
}

function resolveDeviceBackend(requestedDevice) {
  const req = (requestedDevice || 'auto').toLowerCase().trim();
  const amevaRuntime = _resolveAmevaRuntime();

  if (req === 'auto') {
    if (!amevaRuntime) {
      console.log('[INFO] amv-runtime is not installed. Defaulting to CPU backend.');
      return { effectiveDevice: 'cpu', nglLayers: 0 };
    }
    const profile = detectHardwareProfile();
    if (isAdreno650OrUnsupported(profile)) {
      console.log('[INFO] Qualcomm Adreno 650 lacks storageBuffer8BitAccess required for quantized Vulkan compute shaders. Defaulting to CPU backend.');
      return { effectiveDevice: 'cpu', nglLayers: 0 };
    }
    return { effectiveDevice: profile.recommendedBackend, nglLayers: profile.recommendedNgl };
  }

  if (req === 'npu' || req === 'tpu') {
    const profile = detectHardwareProfile();
    const npuDesc = (profile.npuProfile && profile.npuProfile.available)
      ? `${profile.npuProfile.chipsetName} / ${profile.npuProfile.dspArchitecture}`
      : 'Hardware not detected';
    throw new Error(
      `[amv-diffusion] Native NPU/TPU acceleration (${npuDesc}) requires Qualcomm QNN / LiteRT C++ Graph Runtime (scheduled for v2.0 roadmap). ` +
      `Currently, full hardware acceleration is supported via Vulkan GPU (device='vulkan') and ARM NEON (device='cpu'). ` +
      `Please use device='vulkan' or device='auto'.`
    );
  }

  if (req === 'vulkan' || req === 'gpu') {
    if (!amevaRuntime) {
      throw new Error(
        "[ERROR: AMEVA-DIFFUSION-E001] GPU acceleration requires 'amv-runtime'.\n" +
        "Cause: Hardware abstraction provider 'amv-runtime' is not installed.\n" +
        "Action Required: Install the hardware acceleration package via:\n" +
        "  - Node.js: npm install amv-runtime\n" +
        "  - Python: pip install amv-runtime\n" +
        "Documentation: https://github.com/uno-km/amv-runtime-releases"
      );
    }
    const profile = detectHardwareProfile();
    if (isAdreno650OrUnsupported(profile)) {
      throw new Error(
        "[ERROR: AMEVA-DIFFUSION-E003] Vulkan GPU acceleration is not supported on this Adreno GPU.\n" +
        "Cause: Qualcomm Adreno 650 driver lacks storageBuffer8BitAccess (storageBuffer8BitAccess=0), " +
        "which is required by ggml-vulkan compute shaders for quantized matrix multiplication.\n" +
        "Action Required: Use CPU backend via --backend cpu or --backend auto."
      );
    }
    if (profile.vulkanAvailable) {
      return { effectiveDevice: 'vulkan', nglLayers: 99 };
    }
    throw new Error(
      "[ERROR: AMEVA-DIFFUSION-E002] Vulkan GPU acceleration was explicitly requested (device='vulkan' / 'gpu'), " +
      "but no accessible Vulkan driver (.so) was found on this system. " +
      "Execution halted strictly without silent fallback to prevent unexpected CPU execution."
    );
  }

  if (req === 'opencl') {
    const profile = detectHardwareProfile();
    if (profile.openclAvailable) {
      return { effectiveDevice: 'opencl', nglLayers: 32 };
    }
    throw new Error(
      "[amv-diffusion] OpenCL acceleration was explicitly requested (device='opencl'), " +
      "but no accessible OpenCL driver (.so) was found on this system. " +
      "Execution halted strictly without silent fallback to prevent unexpected CPU execution."
    );
  }

  if (req === 'cpu') {
    return { effectiveDevice: 'cpu', nglLayers: 0 };
  }

  throw new Error(`[amv-diffusion] Unknown computing device '${requestedDevice}'. Supported: 'auto', 'cpu', 'vulkan', 'opencl'.`);
}

const ENGINE_ERROR_RE = /^\W*(?:\S+:\s*)?(?:fatal\s+)?error\b|\[error\s*\]|GGML_ASSERT|terminate called|CANNOT LINK EXECUTABLE/i;

/** Message for an engine that stopped with an error, with the engine's own error line first. */
function describeEngineFailure(code, engineErrors, stderrText) {
  const detail = stderrText.trim() ? `\nDetails: ${stderrText.trim().slice(-500)}` : '';
  const cause = engineErrors.length ? `: ${engineErrors.join('\n')}` : '.';
  return `Engine failed with exit code ${code}${cause}${detail}`;
}

function getSdCliGpuArgs(device, ngl) {
  const args = [];
  if (device === 'cpu') {
    args.push('--offload-to-cpu');
  }
  return args;
}

// ------------------------------------------------------------------------------
// Memory & Optimal Thread Count
// ------------------------------------------------------------------------------

function getMemoryInfo() {
  const metrics = {
    mem_total_mb: 0,
    mem_available_mb: 0,
    swap_total_mb: 0,
    swap_free_mb: 0,
    effective_total_mb: 0,
    effective_available_mb: 0
  };

  if (fs.existsSync('/proc/meminfo')) {
    try {
      const text = fs.readFileSync('/proc/meminfo', 'utf-8');
      for (const line of text.split('\n')) {
        const parts = line.split(':');
        if (parts.length === 2) {
          const k = parts[0].trim();
          const v = parseInt(parts[1].trim().split(/\s+/)[0], 10);
          if (!isNaN(v)) {
            const mb = Math.floor(v / 1024);
            if (k === 'MemTotal') metrics.mem_total_mb = mb;
            else if (k === 'MemAvailable') metrics.mem_available_mb = mb;
            else if (k === 'SwapTotal') metrics.swap_total_mb = mb;
            else if (k === 'SwapFree') metrics.swap_free_mb = mb;
          }
        }
      }
      metrics.effective_total_mb = metrics.mem_total_mb + metrics.swap_total_mb;
      metrics.effective_available_mb = metrics.mem_available_mb + metrics.swap_free_mb;
      return metrics;
    } catch (err) {
      if (process.env.DEBUG) {
        console.debug('[amv-diffusion] /proc/meminfo parse note:', err.message);
      }
    }
  }

  const total = Math.floor(os.totalmem() / (1024 * 1024));
  const free = Math.floor(os.freemem() / (1024 * 1024));
  metrics.mem_total_mb = total;
  metrics.mem_available_mb = free;
  metrics.effective_total_mb = total;
  metrics.effective_available_mb = free;
  return metrics;
}

function checkMemorySafety(requiredMb = 1500) {
  const mem = getMemoryInfo();
  const avail = mem.effective_available_mb;
  if (mem.effective_total_mb === 0) {
    return { safe: true, message: 'Memory inspection bypassed on host OS.' };
  }
  if (avail < requiredMb) {
    return {
      safe: false,
      message: `Available memory (${avail} MB) is below threshold (${requiredMb} MB). Please enable Samsung RAM Plus.`
    };
  }
  return { safe: true, message: `Memory check passed: ${avail} MB available.` };
}

function getOptimalThreadCount() {
  const totalCores = os.cpus().length || 4;
  if (isArm64()) {
    if (totalCores >= 8) return 4;
    if (totalCores >= 6) return 4;
    if (totalCores >= 4) return 4;
    return Math.max(1, totalCores);
  }
  return Math.max(1, Math.min(8, totalCores > 4 ? Math.floor(totalCores / 2) : totalCores));
}

// ------------------------------------------------------------------------------
// Cache and Hub
// ------------------------------------------------------------------------------

function getCacheDir() {
  if (activeCacheDir) return activeCacheDir;
  const envCache = process.env.TERMUX_DIFFUSION_CACHE;
  const base = envCache ? path.resolve(envCache) : path.join(os.homedir(), '.cache', 'termux-diffusion');
  const modelsDir = path.join(base, 'models');
  if (!fs.existsSync(modelsDir)) {
    fs.mkdirSync(modelsDir, { recursive: true });
  }
  return modelsDir;
}

function setCacheDir(customPath) {
  const resolved = path.resolve(customPath);
  if (!fs.existsSync(resolved)) {
    fs.mkdirSync(resolved, { recursive: true });
  }
  activeCacheDir = resolved;
  return activeCacheDir;
}

function registerModel(name, options) {
  customRegistry[name] = {
    repo_id: String(options.repo_id || options.repoId || ''),
    filename: String(options.filename || ''),
    alias: String(options.alias || `${name}.gguf`),
    description: String(options.description || `Custom model ${name}`),
    default_steps: Number(options.steps || options.default_steps || 10),
    default_cfg: Number(options.cfg || options.default_cfg || 4.0),
    sha256: options.sha256 ? String(options.sha256) : null
  };
}

function listPresets() {
  return Object.assign({}, DEFAULT_PRESETS, customRegistry);
}

/** Name of the preset that is meant by a preset name, by another name of it ('z-image') or by its file name; else null. */
function presetNameOf(name) {
  const presets = listPresets();
  if (presets[name]) {
    const alias = presets[name].alias;
    return !presets[name].repo_id && presets[alias] ? alias : name;
  }
  return Object.keys(presets).find((key) => presets[key].repo_id &&
    (presets[key].alias === name || (String(name).endsWith('.gguf') && presets[key].filename === name))) || null;
}

function isModelCached(modelNameOrPath, cacheDir) {
  const targetDir = cacheDir ? path.resolve(cacheDir) : getCacheDir();
  if (fs.existsSync(path.resolve(modelNameOrPath))) return true;
  if (fs.existsSync(path.join(targetDir, modelNameOrPath))) return true;

  const known = presetNameOf(modelNameOrPath);
  if (known) {
    const { alias, filename } = listPresets()[known];
    if (fs.existsSync(path.join(targetDir, alias || filename))) return true;
  }
  return false;
}

function listCachedModels(cacheDir) {
  const targetDir = cacheDir ? path.resolve(cacheDir) : getCacheDir();
  if (!fs.existsSync(targetDir)) return [];
  const files = fs.readdirSync(targetDir);
  const results = [];
  for (const f of files) {
    if (f.endsWith('.gguf')) {
      const fullPath = path.join(targetDir, f);
      const stat = fs.statSync(fullPath);
      results.push({
        name: f,
        path: fullPath,
        size_mb: Math.round((stat.size / (1024 * 1024)) * 100) / 100,
        mtime: stat.mtime,
        is_valid_gguf: validateGgufFile(fullPath)
      });
    }
  }
  return results;
}

function clearCache(cacheDir, modelName) {
  const targetDir = cacheDir ? path.resolve(cacheDir) : getCacheDir();
  if (!fs.existsSync(targetDir)) return 0;
  let count = 0;
  if (modelName) {
    const fname = modelName.endsWith('.gguf') ? modelName : `${modelName}.gguf`;
    const full = path.join(targetDir, fname);
    if (fs.existsSync(full)) {
      fs.unlinkSync(full);
      count++;
    }
  } else {
    for (const f of fs.readdirSync(targetDir)) {
      if (f.endsWith('.gguf')) {
        fs.unlinkSync(path.join(targetDir, f));
        count++;
      }
    }
  }
  return count;
}

// ------------------------------------------------------------------------------
// Download Manager with HTTP Range Resumable Transfers
// ------------------------------------------------------------------------------

async function downloadModel(modelNameOrUrl, options = {}) {
  if (typeof modelNameOrUrl === 'string' && fs.existsSync(modelNameOrUrl)) {
    return path.resolve(modelNameOrUrl);
  }

  const targetDir = options.cacheDir ? path.resolve(options.cacheDir) : getCacheDir();
  if (!fs.existsSync(targetDir)) fs.mkdirSync(targetDir, { recursive: true });

  const presets = listPresets();
  let downloadUrl, targetFilename;

  const known = presetNameOf(modelNameOrUrl);
  if (known) {
    const info = presets[known];
    targetFilename = info.alias || info.filename;
    downloadUrl = `https://huggingface.co/${info.repo_id}/resolve/main/${info.filename}`;
  } else if (modelNameOrUrl.startsWith('http://') || modelNameOrUrl.startsWith('https://')) {
    downloadUrl = modelNameOrUrl;
    targetFilename = modelNameOrUrl.split('?')[0].replace(/\/+$/, '').split('/').pop();
    if (!targetFilename.endsWith('.gguf')) targetFilename += '.gguf';
  } else if (modelNameOrUrl.includes('/')) {
    const parts = modelNameOrUrl.split('/');
    if (parts.length === 3) {
      targetFilename = parts[2];
      downloadUrl = `https://huggingface.co/${parts[0]}/${parts[1]}/resolve/main/${parts[2]}`;
    } else {
      throw new Error(`Custom model reference should be 'org/repo/file.gguf' or a direct URL.`);
    }
  } else {
    throw new Error(`Unknown model preset: '${modelNameOrUrl}'. Available: ${Object.keys(presets).join(', ')}`);
  }

  const finalPath = path.join(targetDir, targetFilename);
  if (fs.existsSync(finalPath) && !options.force) {
    return finalPath;
  }

  const tempPath = path.join(targetDir, `${targetFilename}.${process.pid}.part`);
  console.log(`[Download] [amv-diffusion] Downloading model '${targetFilename}' (${downloadUrl})...`);

  let redirectCount = 0;
  await new Promise((resolve, reject) => {
    function fetchUrl(currentUrl) {
      if (++redirectCount > 10) {
        return reject(new Error(`Too many HTTP redirects (exceeded limit of 10) while downloading: ${downloadUrl}`));
      }
      const headers = { 'User-Agent': `amv-diffusion-node/${PACKAGE_VERSION}` };
      let existingBytes = 0;

      if (fs.existsSync(tempPath)) {
        try {
          existingBytes = fs.statSync(tempPath).size;
          if (existingBytes > 0) {
            headers['Range'] = `bytes=${existingBytes}-`;
          }
        } catch (err) {
          if (process.env.DEBUG) {
            console.debug('[amv-diffusion] statSync tempPath note:', err.message);
          }
        }
      }

      const req = https.get(currentUrl, { headers }, (res) => {
        if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
          res.resume();
          return fetchUrl(new URL(res.headers.location, currentUrl).href);
        }
        if (res.statusCode === 416) {
          if (fs.existsSync(tempPath)) {
            try {
              fs.unlinkSync(tempPath);
            } catch (err) {
              console.warn('[amv-diffusion] Notice: Failed removing invalid partial download file:', err.message);
            }
          }
          return fetchUrl(currentUrl);
        }
        if ((res.statusCode === 429 || res.statusCode === 503) && redirectCount <= 10) {
          res.resume();
          console.warn(`[amv-diffusion] Notice: HTTP ${res.statusCode} Rate limited. Retrying in 2.0s...`);
          setTimeout(() => fetchUrl(currentUrl), 2000);
          return;
        }
        if (res.statusCode !== 200 && res.statusCode !== 206) {
          return reject(new Error(`Failed with HTTP ${res.statusCode} from ${currentUrl}`));
        }

        const isResumed = res.statusCode === 206;
        const totalContent = parseInt(res.headers['content-length'] || '0', 10);
        const totalBytes = isResumed ? existingBytes + totalContent : totalContent;
        let downloadedBytes = isResumed ? existingBytes : 0;
        const fileStream = fs.createWriteStream(tempPath, { flags: isResumed ? 'a' : 'w' });

        fileStream.on('error', (err) => {
          res.destroy();
          reject(err);
        });

        res.on('data', (chunk) => {
          downloadedBytes += chunk.length;
          const ok = fileStream.write(chunk);
          if (!ok) {
            res.pause();
            fileStream.once('drain', () => res.resume());
          }
          if (totalBytes > 0) {
            const pct = ((downloadedBytes / totalBytes) * 100).toFixed(1);
            const mbDone = (downloadedBytes / (1024 * 1024)).toFixed(1);
            const mbTotal = (totalBytes / (1024 * 1024)).toFixed(1);
            process.stdout.write(`  [Progress] Progress: ${mbDone}MB / ${mbTotal}MB (${pct}%) [Resumed: ${isResumed ? 'Y' : 'N'}]\r`);
          }
        });

        res.on('end', () => {
          fileStream.end(() => {
            process.stdout.write('\n');
            if (totalBytes > 0 && downloadedBytes !== totalBytes) {
              return reject(new Error(`The download of ${targetFilename} ended early: ${downloadedBytes} of ${totalBytes} bytes.`));
            }
            atomicReplaceFileSync(tempPath, finalPath);
            console.log(`[OK] [amv-diffusion] Model downloaded & cached at: ${finalPath}`);
            resolve(finalPath);
          });
        });

        res.on('error', (err) => {
          fileStream.destroy();
          reject(err);
        });
      });

      req.on('error', reject);
    }

    fetchUrl(downloadUrl);
  }).catch((err) => {
    // Its name belongs to this process: nobody could go on with it.
    fs.rmSync(tempPath, { force: true });
    throw err;
  });

  return finalPath;
}

async function resolveModelPath(modelNameOrPath, cacheDir) {
  const targetDir = cacheDir ? path.resolve(cacheDir) : getCacheDir();
  if (fs.existsSync(path.resolve(modelNameOrPath))) return path.resolve(modelNameOrPath);
  if (fs.existsSync(path.join(targetDir, modelNameOrPath))) return path.join(targetDir, modelNameOrPath);

  const known = presetNameOf(modelNameOrPath);
  if (known) {
    const { alias, filename } = listPresets()[known];
    // The Python package may have kept a GGUF file under its own name.
    for (const name of [alias, String(filename).endsWith('.gguf') ? filename : null]) {
      if (name && fs.existsSync(path.join(targetDir, name))) return path.join(targetDir, name);
    }
    return await downloadModel(known, { cacheDir: targetDir });
  }

  if (modelNameOrPath.startsWith('http://') || modelNameOrPath.startsWith('https://') || modelNameOrPath.includes('/')) {
    return await downloadModel(modelNameOrPath, { cacheDir: targetDir });
  }

  throw new Error(`Could not resolve model '${modelNameOrPath}'`);
}

function locateSdCli(backend) {
  const binDir = path.join(os.homedir(), '.cache', 'termux-diffusion', 'bin');
  let candidates;
  if (backend === 'cpu') {
    candidates = ['sd-cli-cpu', 'sd-cli-source-cpu', 'sd-cli', 'sd-cli.exe', 'sd', 'sd.exe'];
  } else if (backend === 'vulkan' || backend === 'gpu') {
    candidates = ['sd-cli-vulkan', 'sd-cli-source-vulkan', 'sd-cli', 'sd-cli.exe', 'sd', 'sd.exe'];
  } else {
    candidates = ['sd-cli', 'sd-cli.exe', 'sd', 'sd.exe', 'sd-cli-vulkan', 'sd-cli-cpu'];
  }

  for (const name of candidates) {
    const p = path.join(binDir, name);
    if (isExecutable(p)) return p;
  }

  const prefixBin = '/data/data/com.termux/files/usr/bin/sd-cli';
  if (isExecutable(prefixBin)) return prefixBin;

  for (const name of ['sd-cli', 'sd-cli.exe']) {
    const localBin = path.join(os.homedir(), '.local', 'bin', name);
    if (isExecutable(localBin)) return localBin;
  }

  const whichCmd = process.platform === 'win32' ? 'where' : 'which';
  for (const name of ['sd-cli', 'sd']) {
    const whichRes = spawnSync(whichCmd, [name], { encoding: 'utf-8' });
    if (whichRes.status === 0 && whichRes.stdout.trim()) {
      const found = whichRes.stdout.trim().split('\r\n')[0].split('\n')[0];
      if (isExecutable(found)) return found;
    }
  }
  return null;
}

function getGalaxyGalleryDir() {
  const p1 = path.join(os.homedir(), 'storage', 'pictures', 'TermuxDiffusion');
  if (fs.existsSync(path.dirname(p1))) {
    try {
      if (!fs.existsSync(p1)) fs.mkdirSync(p1, { recursive: true });
      return p1;
    } catch (_) {}
  }
  const fallback = path.join(getCacheDir(), 'outputs');
  try {
    if (!fs.existsSync(fallback)) fs.mkdirSync(fallback, { recursive: true });
  } catch (_) {}
  return fallback;
}

function exportToAndroidGallery(sourcePath, destinationName) {
  try {
    const destDir = getGalaxyGalleryDir();
    const fallbackDir = path.join(getCacheDir(), 'outputs');
    const destName = destinationName || path.basename(sourcePath);
    const destPath = path.join(destDir, destName);

    if (destDir === fallbackDir && isAndroidTermux() && !fs.existsSync(path.join(os.homedir(), 'storage'))) {
      console.warn('[amv-diffusion] Android storage permission not granted. Image saved to app cache: ' + sourcePath + '. Run termux-setup-storage to auto-sync to Gallery.');
      return sourcePath;
    }

    if (path.resolve(sourcePath) !== path.resolve(destPath)) {
      fs.copyFileSync(sourcePath, destPath);
    }

    if (isAndroidTermux()) {
      try {
        spawnSync('am', ['broadcast', '-a', 'android.intent.action.MEDIA_SCANNER_SCAN_FILE', '-d', `file://${destPath}`], { timeout: 3000 });
      } catch (e) {
        console.warn('[amv-diffusion] Media scanner intent warning:', e.message);
      }
    }
    return destPath;
  } catch (err) {
    console.warn('[amv-diffusion] Could not export to Galaxy gallery (permission missing? Run termux-setup-storage):', err.message);
    return null;
  }
}

// Release tag and SHA-256 of the CPU engine files that this package version was tested with.
const ENGINE_RELEASE = 'v3.0.0';
const ENGINE_FILES = {
  'sd-cli-cpu-android-arm64.tar.gz': '40efc24a5be9a8fba1e6e94e23845483726d7386aca7ed98d787ae1534fbeea3',
  'libomp-android-arm64.so': '1e542457489e1355838573a303cb186ebd70c724fbddac0c739fa9a42e13fe75'
};

function engineFileSources(name) {
  const releases = 'https://github.com/uno-km/amv-diffusion/releases';
  const base = process.env.TERMUX_DIFFUSION_RELEASE_BASE || process.env.AMEVA_RELEASE_BASE;
  const tag = process.env.TERMUX_DIFFUSION_RELEASE_TAG;
  // A release chosen through the environment may hold other files than the tested ones, so there is no hash to compare with.
  if (base) return [{ url: `${base.replace(/\/+$/, '')}/${name}`, sha256: '-' }];
  if (tag) return [{ url: `${releases}/download/${tag.replace(/^v?/, 'v')}/${name}`, sha256: '-' }];
  return [`${releases}/download/${ENGINE_RELEASE}/${name}`, `${releases}/latest/download/${name}`]
    .map((url) => ({ url, sha256: ENGINE_FILES[name] }));
}

function fetchEngineFile(name, destination) {
  const problems = [];
  for (const { url, sha256 } of engineFileSources(name)) {
    console.log(`[amv-diffusion] Downloading ${url}`);
    const res = spawnSync(process.execPath, [path.join(__dirname, 'bin', 'fetch-engine.js'), url, destination, sha256], { encoding: 'utf8', timeout: 900000 });
    if (res.status === 0) {
      console.log(`[amv-diffusion] SHA-256 ${sha256 === '-' ? `of the release you chose: ${res.stdout.trim()} (not compared)` : 'matches the tested file.'}`);
      return;
    }
    problems.push(`${url}: ${(res.stderr || (res.error && res.error.message) || `exit ${res.status}`).trim()}`);
  }
  throw new Error(problems.join('\n'));
}

// Library folders for the CPU engine: it needs Termux's libc++_shared.so and the libomp.so next to it.
// The Vulkan and OpenCL engines must not see Termux's folder (see get_clean_execution_env in amv_diffusion/platform.py).
function cpuEngineEnv(baseEnv, ownLibDir) {
  const system = ['/system/', '/vendor/', '/apex/', '/system_ext/', '/odm/', '/product/'];
  const current = (baseEnv.LD_LIBRARY_PATH || '').split(':').filter((dir) => dir && !system.some((prefix) => dir.startsWith(prefix)));
  const dirs = [path.join(baseEnv.PREFIX || '/data/data/com.termux/files/usr', 'lib'), ownLibDir, ...current].filter((dir) => fs.existsSync(dir));
  return Object.assign({}, baseEnv, { LD_LIBRARY_PATH: [...new Set(dirs)].join(':') });
}

function installPrebuiltEngine(cacheRoot) {
  const binDir = path.join(cacheRoot, 'bin');
  const libDir = path.join(cacheRoot, 'lib');
  fs.mkdirSync(binDir, { recursive: true });
  fs.mkdirSync(libDir, { recursive: true });
  const staging = fs.mkdtempSync(path.join(cacheRoot, '.engine-'));
  try {
    const archive = path.join(staging, 'engine.tar.gz');
    fetchEngineFile('sd-cli-cpu-android-arm64.tar.gz', archive);
    fetchEngineFile('libomp-android-arm64.so', path.join(staging, 'libomp.so'));
    const tar = spawnSync('tar', ['-xzf', archive, '-C', staging], { encoding: 'utf8' });
    if (tar.status !== 0) throw new Error(`tar could not unpack the engine: ${(tar.stderr || (tar.error && tar.error.message) || '').trim()}`);
    const unpacked = [path.join(staging, 'bin', 'sd-cli-cpu'), path.join(staging, 'sd-cli-cpu')].find((file) => fs.existsSync(file));
    if (!unpacked) throw new Error('the engine archive does not contain sd-cli-cpu');
    fs.chmodSync(unpacked, 0o755);

    // Start it once before it replaces anything.
    const check = spawnSync(unpacked, ['--version'], { encoding: 'utf8', env: cpuEngineEnv(process.env, staging), timeout: 30000 });
    if (check.status !== 0) throw new Error(`the engine does not start on this device: ${(check.stderr || (check.error && check.error.message) || `exit ${check.status}`).trim()}`);

    atomicReplaceFileSync(path.join(staging, 'libomp.so'), path.join(libDir, 'libomp.so'));
    atomicReplaceFileSync(unpacked, path.join(binDir, 'sd-cli-cpu'));
    const active = path.join(binDir, 'sd-cli');
    const link = path.join(staging, 'sd-cli');
    try {
      fs.symlinkSync('sd-cli-cpu', link);
      fs.renameSync(link, active);
    } catch (err) {
      console.warn(`[amv-diffusion] No symbolic link possible (${err.message}); copying the engine instead.`);
      fs.copyFileSync(path.join(binDir, 'sd-cli-cpu'), active);
      fs.chmodSync(active, 0o755);
    }
    console.log(`[amv-diffusion] CPU engine installed: ${active} (${check.stdout.trim().split('\n')[0]})`);
    return active;
  } finally {
    fs.rmSync(staging, { recursive: true, force: true });
  }
}

function provisionEngine(optionsOrForce = false) {
  const isObj = typeof optionsOrForce === 'object' && optionsOrForce !== null;
  const force = isObj ? Boolean(optionsOrForce.force) : Boolean(optionsOrForce);
  const explicitJobs = isObj ? (optionsOrForce.jobs || optionsOrForce.makeJobs || optionsOrForce.make_jobs) : null;

  const existing = locateSdCli();
  if (existing && !force) return existing;

  const cacheRoot = path.join(os.homedir(), '.cache', 'termux-diffusion');
  const binDir = path.join(cacheRoot, 'bin');
  fs.mkdirSync(binDir, { recursive: true });

  let downloadProblem = 'No prebuilt engine exists for this system (Android arm64 only).';
  if (isAndroidTermux() || process.platform === 'android' || process.env.TERMUX_DIFFUSION_FORCE_PREBUILT) {
    try {
      return installPrebuiltEngine(cacheRoot);
    } catch (err) {
      downloadProblem = err.message;
      console.warn(`[amv-diffusion] The prebuilt engine could not be installed:\n${err.message}`);
    }
  }

  // COMPILATION GATE: Never compile automatically without explicit user opt-in (Zero Silent Fallback)
  if (process.env.TERMUX_DIFFUSION_ALLOW_SOURCE_BUILD !== '1') {
    throw new Error(
      "E_PREBUILT_UNAVAILABLE: Precompiled native CPU engine (sd-cli-cpu) is not installed.\n" +
      "Cause: " + downloadProblem + "\n" +
      "On-device compilation is disabled by default to prevent thermal throttling, excessive battery drain, and memory exhaustion.\n\n" +
      "--> ACTION REQUIRED:\n" +
      "1. Ensure internet access to GitHub and run: 'npx amv-diffusion install'\n" +
      "2. Or manually download 'sd-cli-cpu-android-arm64.tar.gz' and 'libomp-android-arm64.so' from:\n" +
      "     https://github.com/uno-km/amv-diffusion/releases/latest\n" +
      "3. If you explicitly want to compile from C++ source on this device, you MUST specify:\n" +
      "     export TERMUX_DIFFUSION_ALLOW_SOURCE_BUILD=1\n" +
      "   and optionally set compilation cores:\n" +
      "     export TERMUX_DIFFUSION_JOBS=<cores>"
    );
  }

  console.log('[Source-Build] Initializing native ARM64 Bionic CPU engine source compilation...');
  const isTermux = isAndroidTermux();
  if (isTermux) {
    console.log('[Package] Checking required build packages via pkg (clang, make, cmake, git, termux-api, wget)...');
    try {
      spawnSync('pkg', ['install', '-y', 'clang', 'make', 'cmake', 'git', 'termux-api', 'wget'], { stdio: 'inherit' });
    } catch (e) {
      console.warn('[amv-diffusion] pkg install warning:', e.message);
    }
  }

  const buildRoot = path.join(os.homedir(), '.cache', 'termux-diffusion', 'build_src');
  if (!fs.existsSync(buildRoot)) fs.mkdirSync(buildRoot, { recursive: true });
  const repoDir = path.join(buildRoot, 'stable-diffusion.cpp');

  if (!fs.existsSync(repoDir)) {
    console.log('[Download] Cloning stable-diffusion.cpp repository (depth=1, recursive)...');
    spawnSync('git', ['clone', '--depth', '1', '--recursive', 'https://github.com/leejet/stable-diffusion.cpp', repoDir], { stdio: 'inherit', timeout: 180000 });
  }

  console.log('[Submodule] Synchronizing submodules (ggml)...');
  spawnSync('git', ['submodule', 'update', '--init', '--recursive', '--depth', '1'], { cwd: repoDir, stdio: 'inherit', timeout: 180000 });

  const buildDir = path.join(repoDir, 'build');
  if (!fs.existsSync(buildDir)) fs.mkdirSync(buildDir, { recursive: true });

  const hw = detectHardwareProfile();
  console.log(`[Config] Configuring CMake build for SoC: ${hw.socName}, GPU: ${hw.gpuName}, Backend: ${hw.recommendedBackend}...`);

  const cmakeArgs = [
    '..',
    '-DCMAKE_BUILD_TYPE=Release',
    '-DSD_BUILD_EXAMPLES=ON',
    '-DGGML_OPENMP=OFF',
    ...hw.cmakeExtraFlags
  ];

  spawnSync('cmake', cmakeArgs, { cwd: buildDir, stdio: 'inherit' });

  const envJobs = process.env.TERMUX_DIFFUSION_MAKE_JOBS || process.env.TERMUX_DIFFUSION_JOBS;
  let makeJobs;
  if (explicitJobs !== null && explicitJobs !== undefined) {
    makeJobs = Math.max(1, parseInt(explicitJobs, 10));
  } else if (envJobs && !isNaN(parseInt(envJobs, 10))) {
    makeJobs = Math.max(1, parseInt(envJobs, 10));
  } else {
    const memInfo = getMemoryInfo();
    const cpus = (os.cpus() && os.cpus().length) || 2;
    const totalRam = memInfo.effectiveTotalMb || memInfo.totalMb || 4096;
    makeJobs = totalRam < 4096 ? 1 : (totalRam < 8192 ? Math.min(2, cpus) : Math.min(4, cpus));
  }

  console.log(`[Build] Compiling native Bionic binary with clang (make -j${makeJobs})...`);
  spawnSync('make', [`-j${makeJobs}`], { cwd: buildDir, stdio: 'inherit' });

  const compiled = path.join(buildDir, 'bin', 'sd-cli');
  const target = path.join(binDir, 'sd-cli');

  if (fs.existsSync(compiled)) {
    const tempTarget = path.join(binDir, `sd-cli.${process.pid}.part`);
    fs.copyFileSync(compiled, tempTarget);
    fs.chmodSync(tempTarget, 0o755);
    atomicReplaceFileSync(tempTarget, target);
    console.log(`[Done] [amv-diffusion] Engine provisioned successfully at: ${target}`);
    return target;
  }
  throw new Error('Could not find compiled sd-cli binary in build directory.');
}

const DEFAULT_QUALITY_GUARD_NEGATIVE_PROMPT = 'lowres, bad quality, blur, deformed, distorted, extra limbs, artifacts';
let activeDefaultNegativePrompt = null;

function getDefaultNegativePrompt() {
  return activeDefaultNegativePrompt;
}

function setDefaultNegativePrompt(prompt) {
  activeDefaultNegativePrompt = prompt && prompt.trim() ? prompt.trim() : null;
}

function getQualityGuardNegativePrompt() {
  return DEFAULT_QUALITY_GUARD_NEGATIVE_PROMPT;
}

function resolveShimPath() {
  if (process.env.AMEVA_VULKAN_SHIM && fs.existsSync(process.env.AMEVA_VULKAN_SHIM)) {
    return path.resolve(process.env.AMEVA_VULKAN_SHIM);
  }
  const candidates = [
    path.join(os.homedir(), '.cache', 'termux-diffusion', 'lib', 'libegl_shim.so'),
    path.join(os.homedir(), 'libegl_shim.so'),
    '/data/data/com.termux/files/home/libegl_shim.so',
    '/data/data/com.termux/files/usr/lib/libegl_shim.so',
    path.join(os.homedir(), '.local', 'lib', 'libegl_shim.so')
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return path.resolve(p);
  }
  return null;
}

function safeKillProcess(proc, timeoutMs = 2000) {
  // `proc.killed` only says that a signal was sent; exitCode and signalCode say that it ended.
  const ended = () => proc.exitCode !== null || proc.signalCode !== null;
  if (!proc || ended()) return;
  const pid = proc.pid;
  if (!pid) return;
  console.warn(`[amv-diffusion] Initiating child process termination (PID: ${pid})...`);

  try {
    // Step 1: Attempt graceful SIGTERM (to process group if POSIX)
    if (process.platform !== 'win32') {
      try {
        process.kill(-pid, 'SIGTERM');
      } catch (_) {
        proc.kill('SIGTERM');
      }
    } else {
      proc.kill('SIGTERM');
    }

    // Step 2: Escalate to SIGKILL if still running
    const forceKillTimer = setTimeout(() => {
      if (!ended()) {
        console.warn(`[amv-diffusion] Child process (PID: ${pid}) did not exit within ${timeoutMs}ms, escalating to SIGKILL...`);
        try {
          if (process.platform !== 'win32') {
            try {
              process.kill(-pid, 'SIGKILL');
            } catch (_) {
              proc.kill('SIGKILL');
            }
          } else {
            proc.kill('SIGKILL');
          }
        } catch (err) {
          console.error(`[amv-diffusion] Error sending SIGKILL to PID ${pid}:`, err.message);
        }
      }
    }, timeoutMs);

    if (forceKillTimer.unref) forceKillTimer.unref();
  } catch (err) {
    console.error(`[amv-diffusion] Error during child process termination (PID: ${pid}):`, err.message);
  }
}

class DiffusionJob extends EventEmitter {
  constructor(executor) {
    super();
    this.childProcess = null;
    // Default no-op error handler to prevent unhandled 'error' crash
    // when user awaits the job without explicitly attaching a .on('error') listener.
    this.on('error', () => {});
    this._promise = new Promise((resolve, reject) => {
      this._resolve = resolve;
      this._reject = reject;
      if (executor) {
        try {
          executor(resolve, reject, this);
        } catch (err) {
          reject(err);
        }
      }
    });
  }

  then(onFulfilled, onRejected) {
    return this._promise.then(onFulfilled, onRejected);
  }

  catch(onRejected) {
    return this._promise.catch(onRejected);
  }

  finally(onFinally) {
    return this._promise.finally(onFinally);
  }

  async wait() {
    return await this._promise;
  }

  cancel() {
    if (this.childProcess) {
      safeKillProcess(this.childProcess);
      this.emit('cancelled');
    }
  }
}

class TermuxDiffusion {
  constructor(config = {}) {
    this.config = config;
  }

  generate(options) {
    const merged = Object.assign({}, this.config, typeof options === 'string' ? { prompt: options } : options);
    return generate(merged);
  }

  listPresets() {
    return listPresets();
  }
}

const PROGRESS_RE = /(?:\|[=>\s#]+\|\s*)?(?:step\s*)?(\d+)\s*\/\s*(\d+)(?:\s*-\s*([\d\.]+)\s*(s\/it|it\/s))?/i;

function generate(options) {
  if (typeof options === 'string') {
    options = { prompt: options };
  }
  if (!options || !options.prompt || !String(options.prompt).replace(/\x00/g, '').trim()) {
    throw new Error('Prompt is required and cannot be empty.');
  }

  if (options.signal && options.signal.aborted) {
    throw new Error('Inference aborted by signal');
  }

  return new DiffusionJob(async (resolve, reject, job) => {
    let wakeLockAcquired = false;
    const cleanupWakeLock = () => {
      if (wakeLockAcquired && isAndroidTermux()) {
        try {
          spawnSync('termux-wake-unlock', [], { timeout: 1000 });
        } catch (e) {
          if (process.env.DEBUG) {
            console.debug('[amv-diffusion] WakeLock release note:', e.message);
          }
        }
      }
    };

    try {
      const prompt = options.prompt;
      const sanitizedPrompt = String(prompt).replace(/\x00/g, '').replace(/\r\n/g, ' ').replace(/\n/g, ' ').trim();
  const requestedModel = options.model || options.preset || 'realistic';
  // 'z-image' and 'turbo-6b' are other names of a preset.
  const model = listPresets()[requestedModel] ? presetNameOf(requestedModel) : requestedModel;
  const rawDevice = options.device || 'cpu';
  const effectiveNegative = options.negativePrompt !== undefined
    ? options.negativePrompt
    : activeDefaultNegativePrompt;
  const width = options.width || 512;
  const height = options.height || 512;
  // The engine uses a fixed seed when it gets none, so every image would be the same.
  const seed = options.seed != null && options.seed >= 0 ? options.seed : crypto.randomInt(2 ** 32);
  const threads = options.threads || getOptimalThreadCount();
  const timeout = options.timeout || 1800000;
  const lowRamGuard = options.lowRamGuard !== false;

  // Pre-flight memory safety guard
  if (lowRamGuard) {
    const memCheck = checkMemorySafety(1200);
    if (!memCheck.safe) {
      console.warn(`[amv-diffusion] Low RAM Warning: ${memCheck.message}`);
    }
  }

  const { effectiveDevice, nglLayers } = resolveDeviceBackend(rawDevice);

  const presets = listPresets();
  const steps = options.steps || (presets[model] ? presets[model].default_steps : 10);
  const VALID_SAMPLERS = new Set([
    'euler', 'euler_a', 'heun', 'dpm2', 'dpm++2s_a', 'dpm++2m', 'dpm++2mv2', 'ipndm', 'ipndm_v', 'lcm'
  ]);
  const VALID_SCHEDULERS = new Set([
    'default', 'discrete', 'karras', 'exponential', 'ays', 'gits'
  ]);

  const rawSampler = options.samplingMethod || options.sampling_method || options.sampler;
  let effectiveSampler = null;
  if (rawSampler && String(rawSampler).trim()) {
    const sm = String(rawSampler).toLowerCase().trim();
    if (VALID_SAMPLERS.has(sm)) {
      effectiveSampler = sm;
    } else {
      console.warn(`[amv-diffusion] Invalid sampling_method '${rawSampler}'; falling back to engine default ('euler_a'). Valid: ${Array.from(VALID_SAMPLERS).join(', ')}`);
    }
  }

  const rawSchedule = options.schedule;
  let effectiveSchedule = null;
  if (rawSchedule && String(rawSchedule).trim()) {
    const sc = String(rawSchedule).toLowerCase().trim();
    if (VALID_SCHEDULERS.has(sc)) {
      effectiveSchedule = sc;
    } else {
      console.warn(`[amv-diffusion] Invalid schedule '${rawSchedule}'; falling back to engine default ('default'). Valid: ${Array.from(VALID_SCHEDULERS).join(', ')}`);
    }
  }

  const vaeTiling = !!(options.vaeTiling || options.vae_tiling);

  const rawInitImg = options.initImg || options.init_img;
  let effectiveInitPath = null;
  let effectiveStrength = null;
  if (rawInitImg && String(rawInitImg).trim()) {
    effectiveInitPath = path.resolve(String(rawInitImg).trim());
    if (!fs.existsSync(effectiveInitPath)) {
      throw new Error(`[amv-diffusion] Img2Img source image file does not exist: ${effectiveInitPath}`);
    }

    const rawStrength = options.strength;
    if (rawStrength !== undefined && rawStrength !== null) {
      const sNum = parseFloat(rawStrength);
      if (isNaN(sNum) || sNum < 0.0) {
        console.warn(`[amv-diffusion] Img2Img strength (${rawStrength}) is below 0.0; auto-clamping to 0.0.`);
        effectiveStrength = 0.0;
      } else if (sNum > 1.0) {
        console.warn(`[amv-diffusion] Img2Img strength (${rawStrength}) is above 1.0; auto-clamping to 1.0.`);
        effectiveStrength = 1.0;
      } else {
        effectiveStrength = sNum;
      }
    } else {
      effectiveStrength = 0.75;
    }
  }

  const rawLoraDir = options.loraDir || options.lora_dir;
  let effectiveLoraPath = null;
  if (rawLoraDir && String(rawLoraDir).trim()) {
    effectiveLoraPath = path.resolve(String(rawLoraDir).trim());
    if (!fs.existsSync(effectiveLoraPath)) {
      throw new Error(`[amv-diffusion] LoRA directory does not exist: ${effectiveLoraPath}`);
    }
  }

  const rawClipSkip = options.clipSkip || options.clip_skip;
  let effectiveClipSkip = null;
  if (rawClipSkip !== undefined && rawClipSkip !== null) {
    const csNum = parseInt(rawClipSkip, 10);
    if (isNaN(csNum) || csNum < 1) {
      console.warn(`[amv-diffusion] clip_skip (${rawClipSkip}) is below 1; auto-clamping to 1.`);
      effectiveClipSkip = 1;
    } else if (csNum > 2) {
      console.warn(`[amv-diffusion] clip_skip (${rawClipSkip}) is above standard 2; auto-clamping to 2.`);
      effectiveClipSkip = 2;
    } else {
      effectiveClipSkip = csNum;
    }
  }

  const rawControlNet = options.controlNet || options.control_net;
  let effectiveCnetPath = null;
  let effectiveCimgPath = null;
  let effectiveCstrength = null;
  if (rawControlNet && String(rawControlNet).trim()) {
    effectiveCnetPath = path.resolve(String(rawControlNet).trim());
    if (!fs.existsSync(effectiveCnetPath)) {
      throw new Error(`[amv-diffusion] ControlNet model file does not exist: ${effectiveCnetPath}`);
    }

    const rawControlImage = options.controlImage || options.control_image;
    if (rawControlImage && String(rawControlImage).trim()) {
      effectiveCimgPath = path.resolve(String(rawControlImage).trim());
      if (!fs.existsSync(effectiveCimgPath)) {
        throw new Error(`[amv-diffusion] ControlNet control image does not exist: ${effectiveCimgPath}`);
      }
    }

    const rawCstrength = options.controlStrength || options.control_strength;
    if (rawCstrength !== undefined && rawCstrength !== null) {
      const csNum = parseFloat(rawCstrength);
      if (isNaN(csNum) || csNum < 0.0) {
        console.warn(`[amv-diffusion] ControlNet strength (${rawCstrength}) is below 0.0; auto-clamping to 0.0.`);
        effectiveCstrength = 0.0;
      } else if (csNum > 2.0) {
        console.warn(`[amv-diffusion] ControlNet strength (${rawCstrength}) is above 2.0; auto-clamping to 2.0.`);
        effectiveCstrength = 2.0;
      } else {
        effectiveCstrength = csNum;
      }
    } else {
      effectiveCstrength = 0.9;
    }
  }

  const rawTaesd = options.taesd;
  let effectiveTaesdPath = null;
  if (rawTaesd && String(rawTaesd).trim()) {
    const wanted = String(rawTaesd).trim();
    if (rawTaesd === true || wanted === 'auto') {
      // The decoder belongs to the model family: taef1 for FLUX and Z-Image, taesd for SD 1.x and 2.x.
      const family = `${model} ${options.diffusionModel || options.diffusion_model || ''}`.toLowerCase();
      const isFlux = /flux|z[-_]image|turbo-6b/.test(family);
      if (!isFlux && !fs.existsSync(path.join(getCacheDir(), 'taesd.safetensors'))) {
        throw new Error("[amv-diffusion] taesd 'auto': the fast decoder for this model family is not there (taesd.safetensors in " +
          `${getCacheDir()}). Leave out taesd, or pass the path of the decoder that fits your model.`);
      }
      effectiveTaesdPath = await resolveModelPath(isFlux ? 'taef1.safetensors' : 'taesd.safetensors');
    } else {
      effectiveTaesdPath = path.resolve(wanted);
    }
    if (!fs.existsSync(effectiveTaesdPath)) {
      throw new Error(`[amv-diffusion] TAESD model file does not exist: ${effectiveTaesdPath}`);
    }
  }

  // Locate or Auto-provision Native sd-cli Engine FIRST (before downloading 1.5GB model weights)
  let sdCli = locateSdCli(effectiveDevice);

  if (!sdCli) {
    if (options.autoProvision) {
      console.log('[Start] [amv-diffusion] sd-cli binary not found in standard paths. Attempting auto-provisioning as requested...');
      sdCli = provisionEngine();
    } else {
      throw new Error(
        "[amv-diffusion] Native 'sd-cli' binary not found on this system. " +
        "Please run 'npx amv-diffusion install' via CLI or pass '{ autoProvision: true }' to generate()."
      );
    }
  }

  const modelPath = await resolveModelPath(model);

  const timestamp = Math.floor(Date.now() / 1000);
  const requestedPath = options.output || options.outputPath;
  const outPath = requestedPath ? path.resolve(requestedPath) : path.join(getGalaxyGalleryDir(), `ai_gen_${timestamp}.png`);

  if (!fs.existsSync(path.dirname(outPath))) {
    fs.mkdirSync(path.dirname(outPath), { recursive: true });
  }

  const cmdArgs = [
    '-p', sanitizedPrompt,
    '-W', String(width),
    '-H', String(height),
    '-t', String(threads),
    '--steps', String(steps),
    '--cfg-scale', String(options.cfgScale || (presets[model] ? presets[model].default_cfg : 4.0)),
    '-o', outPath
  ];

  const diffusionModelOpt = options.diffusionModel || options.diffusion_model;
  if (diffusionModelOpt && String(diffusionModelOpt).trim()) {
    cmdArgs.push('--diffusion-model', await resolveModelPath(String(diffusionModelOpt).trim()));
  } else if (presets[model] && presets[model].is_dit) {
    cmdArgs.push('--diffusion-model', modelPath);
  } else {
    cmdArgs.push('-m', modelPath);
  }

  const llmOpt = options.llm;
  if (llmOpt && String(llmOpt).trim()) {
    cmdArgs.push('--llm', await resolveModelPath(String(llmOpt).trim()));
  } else if (presets[model] && presets[model].default_llm) {
    cmdArgs.push('--llm', await resolveModelPath(presets[model].default_llm));
  }

  const vaeOpt = options.vae;
  if (effectiveTaesdPath) {
    cmdArgs.push('--taesd', effectiveTaesdPath);
  } else if (presets[model] && presets[model].default_taesd && !vaeOpt) {
    // Without a decoder the engine cannot make a picture: a failed download is an error here.
    cmdArgs.push('--taesd', await resolveModelPath(presets[model].default_taesd));
  } else if (vaeOpt && String(vaeOpt).trim()) {
    cmdArgs.push('--vae', await resolveModelPath(String(vaeOpt).trim()));
  } else if (presets[model] && presets[model].default_vae) {
    cmdArgs.push('--vae', await resolveModelPath(presets[model].default_vae));
  }

  const vaeFormat = options.vaeFormat || options.vae_format || (presets[model] ? presets[model].default_vae_format : null);
  if (vaeFormat && String(vaeFormat).trim()) {
    cmdArgs.push('--vae-format', String(vaeFormat).trim());
  }

  if (options.clipL || options.clip_l) {
    cmdArgs.push('--clip_l', await resolveModelPath(String(options.clipL || options.clip_l).trim()));
  }

  if (options.offloadToCpu || options.offload_to_cpu) cmdArgs.push('--offload-to-cpu');
  if (options.clipOnCpu || options.clip_on_cpu) cmdArgs.push('--clip-on-cpu');
  if (options.vaeOnCpu || options.vae_on_cpu) cmdArgs.push('--vae-on-cpu');
  if (options.mmap !== false) cmdArgs.push('--mmap');
  if (options.diffusionFa || options.diffusion_fa) cmdArgs.push('--diffusion-fa');
  if (options.guidance !== undefined && options.guidance !== null) cmdArgs.push('--guidance', String(options.guidance));

  if (effectiveNegative) {
    const sanitizedNeg = String(effectiveNegative).replace(/\x00/g, '').replace(/\r\n/g, ' ').replace(/\n/g, ' ').trim();
    if (sanitizedNeg) cmdArgs.push('-n', sanitizedNeg);
  }
  cmdArgs.push('--seed', String(seed));

  const customBackend = options.backend;
  if (customBackend && String(customBackend).trim()) {
    cmdArgs.push('--backend', String(customBackend).trim());
  } else if (effectiveDevice === 'vulkan' || effectiveDevice === 'gpu') {
    const bClip = (options.clipOnCpu || options.clip_on_cpu) ? 'cpu' : 'vulkan0';
    const bVae = (options.vaeOnCpu || options.vae_on_cpu) ? 'cpu' : 'vulkan0';
    cmdArgs.push('--backend', `clip=${bClip},diffusion=vulkan0,vae=${bVae}`);
  }

  if (options.maxVram || options.max_vram) cmdArgs.push('--max-vram', String(options.maxVram || options.max_vram));
  if (options.streamLayers || options.stream_layers) cmdArgs.push('--stream-layers');
  if (options.paramsBackend || options.params_backend) cmdArgs.push('--params-backend', String(options.paramsBackend || options.params_backend));

  if (effectiveSampler) cmdArgs.push('--sampling-method', effectiveSampler);
  if (effectiveSchedule && effectiveSchedule !== 'default') cmdArgs.push('--schedule', effectiveSchedule);
  if (vaeTiling) cmdArgs.push('--vae-tiling');
  if (effectiveInitPath) {
    cmdArgs.push('-i', effectiveInitPath);
    cmdArgs.push('--strength', String(effectiveStrength));
  }
  if (effectiveLoraPath) cmdArgs.push('--lora-model-dir', effectiveLoraPath);
  if (effectiveClipSkip) cmdArgs.push('--clip-skip', String(effectiveClipSkip));
  if (effectiveCnetPath) {
    cmdArgs.push('--control-net', effectiveCnetPath);
    if (effectiveCimgPath) cmdArgs.push('--control-image', effectiveCimgPath);
    cmdArgs.push('--control-strength', String(effectiveCstrength));
  }

  const isSafeMode = options.safeMode || options.safe_mode || options.keepAppsAlive || options.keep_apps_alive;
  if (isSafeMode) {
    cmdArgs.push('--safe-mode');
  }
  const rawDuty = options.gpuDutyCycle || options.gpu_duty_cycle;
  if (rawDuty !== undefined && rawDuty !== null) {
    cmdArgs.push('--gpu-duty-cycle', String(rawDuty));
  }

  const gpuArgs = getSdCliGpuArgs(effectiveDevice, nglLayers);
  cmdArgs.push(...gpuArgs);

  console.log(`[Render] [amv-diffusion] Rendering with '${model}' (${steps} steps, ${threads} threads, backend: ${effectiveDevice})...`);
  const startTime = Date.now();

  // Only on request: Termux has one lock for the whole app, and releasing it would end a lock of the user.
  if (options.wakeLock === true && isAndroidTermux()) {
    try {
      spawnSync('termux-wake-lock', [], { timeout: 1000 });
      wakeLockAcquired = true;
    } catch (e) {
      if (process.env.DEBUG) {
        console.debug('[amv-diffusion] WakeLock acquire note:', e.message);
      }
    }
  }

  const env = effectiveDevice === 'cpu'
    ? cpuEngineEnv(process.env, path.join(os.homedir(), '.cache', 'termux-diffusion', 'lib'))
    : Object.assign({}, process.env);
    if (effectiveDevice === 'vulkan' || effectiveDevice === 'gpu') {
      const shimPath = resolveShimPath();
      if (shimPath) {
        const curPreload = env.LD_PRELOAD ? env.LD_PRELOAD.trim() : '';
        if (!curPreload.includes(shimPath)) {
          env.LD_PRELOAD = curPreload ? `${shimPath}:${curPreload}` : shimPath;
        }
      }
    }

    const spawnOpts = { stdio: ['ignore', 'pipe', 'pipe'], env };
    if (process.platform !== 'win32') spawnOpts.detached = true;
    const proc = spawn(sdCli, cmdArgs, spawnOpts);
    job.childProcess = proc;
    let stderrBuffer = '';

    let onAbort = null;
    if (options.signal) {
      if (options.signal.aborted) {
        safeKillProcess(proc);
        cleanupWakeLock();
        const err = new Error('Inference aborted by signal');
        job.emit('error', err);
        return reject(err);
      }
      onAbort = () => {
        safeKillProcess(proc);
        cleanupWakeLock();
        const err = new Error('Inference aborted by signal');
        job.emit('error', err);
        reject(err);
      };
      options.signal.addEventListener('abort', onAbort, { once: true });
    }

    // The engine names its problem first and prints its whole usage text after it.
    const engineErrors = [];
    const partialLine = { stdout: '', stderr: '' };
    const collectEngineErrors = (text, stream) => {
      const lines = (partialLine[stream] + text).split(/[\r\n]+/);
      partialLine[stream] = lines.pop().slice(-1000);
      for (const line of lines) {
        const cleaned = line.replace(/\x1b\[[0-9;]*[a-zA-Z]/g, '').trim();
        if (engineErrors.length < 5 && ENGINE_ERROR_RE.test(cleaned)) engineErrors.push(cleaned);
      }
    };

    let stdoutRemainder = '';
    proc.stdout.on('data', (d) => {
      collectEngineErrors(d.toString(), 'stdout');
      const str = stdoutRemainder + d.toString();
      const segments = str.split(/[\r\n]+/);
      stdoutRemainder = segments.pop();

      for (const seg of segments) {
        const cleaned = seg.replace(/\x1b\[[0-9;]*[a-zA-Z]/g, '').trim();
        if (!cleaned) continue;

        const m = cleaned.match(PROGRESS_RE);
        if (m) {
          const curStep = parseInt(m[1], 10);
          const totSteps = parseInt(m[2], 10);
          const speedVal = m[3] ? parseFloat(m[3]) : null;
          const unit = m[4];
          let speedSec = null;
          if (unit === 's/it') speedSec = speedVal;
          else if (unit === 'it/s' && speedVal > 0) speedSec = 1.0 / speedVal;
          const etaSec = speedSec != null ? Math.round((totSteps - curStep) * speedSec * 10) / 10 : null;
          const pct = totSteps > 0 ? Math.round((curStep / totSteps) * 1000) / 10 : 0.0;

          const progressEvt = {
            event: 'progress',
            phase: 'sampling',
            step: curStep,
            totalSteps: totSteps,
            percent: pct,
            etaSeconds: etaSec,
            speedSecPerIt: speedSec,
            timestamp: Date.now() / 1000
          };
          job.emit('progress', progressEvt);
          if (typeof options.onProgress === 'function') {
            try { options.onProgress(progressEvt); } catch (_) {}
          }
        } else {
          if (cleaned.toLowerCase().includes('step') || cleaned.includes('%')) {
            process.stdout.write(`  [Step] ${cleaned}\n`);
          }
        }
      }
    });

    // Drain stderr stream continuously to prevent 64KB OS pipe buffer deadlock while capping memory buffer to 10KB
    proc.stderr.on('data', (d) => {
      const str = d.toString();
      collectEngineErrors(str, 'stderr');
      stderrBuffer += str;
      if (stderrBuffer.length > 10240) {
        stderrBuffer = stderrBuffer.slice(-10240);
      }
      if (process.env.DEBUG) {
        process.stderr.write(str);
      }
    });

    // Cleanup child process on host process termination without calling process.exit()
    const onHostExit = () => {
      safeKillProcess(proc);
      cleanupWakeLock();
    };
    process.once('exit', onHostExit);
    // The engine has its own process group and would go on alone after Ctrl+C or a termination.
    const onSignal = (signal) => {
      // A program with its own handler decides itself, for example to finish its work first.
      if (process.listeners(signal).some((listener) => !listener.endsDiffusionEngine)) return;
      onHostExit();
      removeHostHandlers();
      // Ours was the last handler: now the signal ends this program as usual.
      if (process.listenerCount(signal) === 0) process.kill(process.pid, signal);
    };
    onSignal.endsDiffusionEngine = true;
    const hostSignals = ['SIGINT', 'SIGTERM', 'SIGHUP'];
    for (const signal of hostSignals) process.on(signal, onSignal);
    const removeHostHandlers = () => {
      process.removeListener('exit', onHostExit);
      for (const signal of hostSignals) process.removeListener(signal, onSignal);
    };

    const timer = setTimeout(() => {
      safeKillProcess(proc);
      cleanupWakeLock();
      const err = new Error(`Inference timed out after ${timeout}ms`);
      job.emit('error', err);
      reject(err);
    }, timeout);

    proc.on('close', (code) => {
      clearTimeout(timer);
      cleanupWakeLock();
      removeHostHandlers();
      if (onAbort && options.signal) {
        options.signal.removeEventListener('abort', onAbort);
      }
      if (code === 0 && isImageFile(outPath)) {
        const elapsedSec = (Date.now() - startTime) / 1000;
        let galleryPath = null;
        if (options.exportGallery !== false) {
          try {
            galleryPath = exportToAndroidGallery(outPath);
          } catch (e) {
            console.warn('[amv-diffusion] Gallery export note:', e.message);
          }
        }

        console.log(`[Done] [amv-diffusion] Image generated in ${elapsedSec.toFixed(1)}s -> ${outPath}`);
        if (galleryPath) {
          console.log(`[Gallery] [Samsung Gallery] Synchronized to: ${galleryPath}`);
        }

        const result = {
          path: outPath,
          outputPath: outPath,
          galleryPath: galleryPath,
          prompt: prompt,
          model: model,
          device: effectiveDevice,
          steps: steps,
          cfgScale: options.cfgScale || (presets[model] ? presets[model].default_cfg : 4.0),
          seed: seed,
          elapsedSec: elapsedSec,
          samplingMethod: effectiveSampler,
          schedule: effectiveSchedule,
          vaeTiling: !!vaeTiling,
          initImg: effectiveInitPath,
          strength: effectiveStrength,
          loraDir: effectiveLoraPath,
          clipSkip: effectiveClipSkip,
          controlNet: effectiveCnetPath,
          controlImage: effectiveCimgPath,
          controlStrength: effectiveCstrength,
          taesd: effectiveTaesdPath
        };
        job.emit('done', result);
        resolve(result);
      } else {
        collectEngineErrors('\n', 'stdout'); // Last line without a line break
        collectEngineErrors('\n', 'stderr');
        const err = new Error(describeEngineFailure(code, engineErrors, stderrBuffer));
        job.emit('error', err);
        reject(err);
      }
    });

    proc.on('error', (err) => {
      clearTimeout(timer);
      cleanupWakeLock();
      removeHostHandlers();
      if (onAbort && options.signal) {
        options.signal.removeEventListener('abort', onAbort);
      }
      job.emit('error', err);
      reject(err);
    });
  } catch (err) {
    cleanupWakeLock();
    job.emit('error', err);
    reject(err);
  }
});
}

/**
 * Launch the AmfyUI Mobile Studio & Web Daemon.
 *
 * @param {Object} [options={}] Server launch options
 * @param {number} [options.port=11553] Server listening port
 * @param {string} [options.host='0.0.0.0'] Host interface to bind
 * @returns {ChildProcess} Spawned process instance
 */
/** Whether the engine really wrote an image: a full disk leaves an empty or cut-off file. */
function isImageFile(file) {
  try {
    const head = Buffer.alloc(8);
    const fd = fs.openSync(file, 'r');
    try {
      if (fs.fstatSync(fd).size <= 8) return false;
      fs.readSync(fd, head, 0, 8, 0);
    } finally {
      fs.closeSync(fd);
    }
    return head.toString('hex') === '89504e470d0a1a0a' || head.readUInt16BE(0) === 0xffd8 || head.toString('latin1', 0, 4) === 'RIFF';
  } catch {
    return false;
  }
}

function launchAmfyUI(options = {}) {
  const port = options.port || 11553;
  const host = options.host || '0.0.0.0';
  const args = ['web', '-p', String(port), '-H', host];
  return spawn('amv-diffusion', args, { stdio: 'inherit' });
}

const npmWorkflow = require('./npm/index.js');

module.exports = {
  generate,
  runWorkflow: npmWorkflow.runWorkflow,
  inspectWorkflow: npmWorkflow.inspectWorkflow,
  launchAmfyUI,
  DiffusionJob,
  TermuxDiffusion,
  downloadModel,
  resolveModelPath,
  registerModel,
  setCacheDir,
  getCacheDir,
  isModelCached,
  listCachedModels,
  clearCache,
  listPresets,
  locateSdCli,
  exportToAndroidGallery,
  detectHardwareProfile,
  detectNpuCapabilities,
  resolveDeviceBackend,
  getSdCliGpuArgs,
  validateGgufFile,
  getMemoryInfo,
  checkMemorySafety,
  getOptimalThreadCount,
  getDefaultNegativePrompt,
  setDefaultNegativePrompt,
  getQualityGuardNegativePrompt,
  provisionEngine,
  DEFAULT_PRESETS
};
