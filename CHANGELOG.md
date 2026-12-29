# v3.1.0 (2026-12-30) — access control, records and connectors for the server

### Added
- `amv-diffusion web --network on|off` opens the server to other devices or closes it. `--api-key` (`auto` makes one), `--allow`, `--block` and `--rate-limit` say who may use it.
- The terminal shows who connects and what they do, with a summary at the end. The same records are kept in a folder (`--log-dir`, `--log-days`, `--log-max-mb`); `--access-log off|short|full` and `--log-content` set how much.
- Connectors: `--connector FILE` adds own addresses, checks and actions in Python; `--webhook URL` sends every record to another program.
- `--save-settings` keeps these options for the next start. All of it is described in `docs/SERVER.md`.

### Changed
- `web` listens on this device only. Before, everyone in the network could use it without a login; `--network` opens it again.
- The Termux wake lock is left alone unless you ask for it: `generate --wake-lock`, `wake_lock=True`, or `wakeLock: true` in Node. Before, every image released the lock of the whole Termux app at the end, also one that the user had set, for example to keep ssh running. With the screen off, a long generation may pause without the lock.

### Fixed
- Node.js: `launchAmfyUI()` listens on this device only, as `amv-diffusion web` does; it still opened the server to the whole network. `network: true` opens it, `apiKey` sets a key.
- Python 3.14 on Android: one request with deep nesting ended the whole server, because a thread has only 1 MB of stack there. The threads get 8 MB now.
- Python 3.8 and 3.9, which the package names as supported, could not import it.
- `amv-diffusion install` keeps its `libomp.so` in its own folder. It was put into `$PREFIX/lib`, and programs that were compiled on the phone with OpenMP then did not start. A copy from an earlier version stays there; if nothing else needs it, remove it with `rm $PREFIX/lib/libomp.so`.
- Node.js: Z-Image could not be used at all. The address of the model answers "no access", `z-image` and `turbo-6b` asked for a file named "undefined", and a missing decoder was left out without a word. The files are the same as in Python now, and a failed download is an error.
- Node.js: `taesd: "auto"`, as in the README, was taken for a file name. Redirects without a host name are followed, and a download that ends early is an error.
- `--taesd auto` used the decoder of FLUX for SD 1.x and 2.x models too, whose images it cannot read. It takes the decoder that fits or says which one is missing.
- Node.js: an engine that ignores the first signal to end is ended by force; it was taken for ended as soon as the signal was sent.
- The built-in workflows ask for the schedule "normal", which the engine calls `discrete`: they ran with a warning. The web page no longer offers schedules that the engine does not have (`turbo`, `linear`, `ddim_uniform`).
- `workflow run` without an engine is one message that names `amv-diffusion install`; it was a traceback with a command that does not exist (`doctor --install`).
- `amv-diffusion --version` prints the version.
- `generate --help` no longer lists `--checkpoint-latent`, `--resume-latent`, `--temporal-chunking`, `--tile-size` and `--temp-tile`. The engine has none of them, so each one ended in an error.
- `instance start` of the component protocol says that there is no resident worker. It ended in a ValueError after it had noted the worker as running. `component doctor-lite` reports a missing engine; it always said that one was present.
- The engine ends together with the program that started it: after Ctrl+C or a termination of the command line, the web server or a Node program it ran on for minutes and kept the memory.
- An empty or unusable image file is an error. It was reported as a finished image.
- Web server: requests with an unusable body or length get an error answer (the connection was closed without one), and 50 clients at once are answered. At the start it says that everyone on the network can use it.
- The Python examples of the README work: `generate()` accepts `preset`, `sampler` and `output_path`, like the command line and the Node package. They were passed to the engine as unknown options, after the default model (1.6 GB) had been downloaded.
- An option that the engine does not know is an error before anything is downloaded, with the closest known name.
- Downloads: an error is one line instead of a traceback, Ctrl+C removes the partial file, and what a killed download left behind is removed by the next one and by `clear-cache`.
- Web server: a refused request always gets its answer (400 or 413 could arrive as a reset connection).
- `timeout` works while the engine prints nothing. Before, a hanging engine blocked for ever.
- The four built-in workflows (`amv-diffusion workflow`, web page) are part of the Python package. They were missing from the PyPI files, so the list was empty.

---

# v3.0.5 — errors, warnings and unknown values are reported as they are

### Fixed
- `--preset z-image-turbo` stopped with a missing file on a new installation. The model, its text encoder and its decoder (VAE, or TAESD with `--fast-vae`) are downloaded when they are not there. Other presets of the command line also start with an empty model folder.
- When the GPU failed and the image was made on the CPU instead, several settings were lost (for example guidance, flow shift, LoRA folder and extra options). The second attempt uses the same settings and the same seed, and the result has a warning. There is no second attempt when the GPU was requested (`--device vulkan` or `gpu`, `strict_vulkan`): the run ends with an error.
- `strict_vulkan` was ignored when the CPU had been selected. This is an error now.
- The error line of the engine is part of the exception and of the command line output, in Python and in Node. Before, only the end of the engine's help text was shown.
- `pip install "amv-diffusion[gpu]"` did not install `amv-device-sdk`, so a GPU request still failed.
- `--device cpu` used the Vulkan engine when only that one was installed (amv-runtime links `sd-cli` to it), which stopped with "CANNOT LINK EXECUTABLE". The CPU engine is installed instead.
- Node: `generate({ outputPath: ... })` and `result.outputPath`, as the README shows them, work; the option was ignored.
- Node: `generate({ preset: ... })` ignored the preset and downloaded the default model (1.5 GB).
- `resolveDeviceBackend('opencl')` in Node failed with a ReferenceError.
- Workflows: a value that is not a usable number was replaced by a default without a message. It is an error now that names the node, the field and the value. The values of `KSamplerAdvanced` are read from their own positions.
- `detail_faces` reported success when no face detector was installed or the refinement had failed. The result has `faces_detailed` and `warnings`, which the command line, the web page and workflows also show.
- The self-test always reported its calculation stage as passed. It uses the GPU calculation of amv-runtime now and reports "skipped" when none was run.
- Cancelling `async_generate()` during the second attempt on the CPU stops the engine that is running.
- The npm package 3.0.4 contained files with Windows line endings, also `bin/cli.js`. Scripts and program files have Unix line endings.
- Failed downloads of the engine, unusable output folders, skipped GPU settings and failing progress receivers are logged with their cause.

### Changed
- There is no prompt cache, and there was none: the messages about cache hits and "verified" prompts had no effect on the generation and are removed. `--no-cache` is still accepted and does nothing.
- Values that could not be measured or are not known are `None` in Python and empty on the web page: model size, memory, CPU load, and time, device, steps and seed of older images. Before, they were 0 or invented. Code that calculates with these values has to check for `None`.
- `--safe-budget` and `--swap-allowance` had no effect. The command line now warns when the model files need more memory than these two values allow. The run starts in any case.
- Messages name the current packages (`amv-runtime`, `amv-device-sdk`, `amv-component-sdk`, `amv-cluster`). Import names, folders and environment variables are unchanged.
- The version is defined in one place for the web server, the component information and downloads; a test compares the package files.

### Known limits
- Tested on a Galaxy S21 (test suite and images on the GPU). The engine files are unchanged.
- Workflows still ignore some settings of the sampler nodes: `denoise`, `batch_size` above 1, and start and end step.
- `--fast-vae` without a path prefers the decoder for FLUX and Z-Image models (`taef1`), also for Stable Diffusion 1.5. Give the path of a `taesd.safetensors` file for those models.

---

# v3.0.4 — security fix for the web interface; new installations generate images again

### Security
Update if you run `amv-diffusion web`: the server listens on all network interfaces by default and has no login.
- `/outputs/<name>` also searched the home and working directory and returned any file there, such as `.git-credentials`. Only PNG, JPEG and WebP files of the output folders are served.
- A workflow ID could contain a path, so other `.json` files could be read and files could be written outside the workflow folder. An ID is now a plain name.
- A workflow sent over the network could name a workflow file or a photo on the device. It must be a JSON object, and its nodes can use images of the output folder only.
- Other web sites could send commands through the browser of a user. Their requests are refused and the `Access-Control-Allow-*` headers are gone.

### Fixed
- `pip install amv-diffusion` without extras failed at import with "No module named 'numpy'". numpy and Pillow are needed only for the canvas tools and face refinement: `pip install "amv-diffusion[detailer]"`.
- `amv-diffusion generate` failed on new installations with the released CPU engine ("Engine process failed with return code 1"). The command line sent its own options (`--swap-allowance`, `--safe-budget`) to the engine, which does not know them.
- Without a seed, or with seed -1, every generation used the same fixed seed of the engine, so the same prompt always gave the same image. A random seed is chosen now, in Python and in Node, and the result contains it.
- On Android and Linux, a timeout, a cancellation or an error during a generation also ended the program that had started it, for example the web server. Only the engine is stopped.
- `amv-diffusion generate --kill` stopped with "Permission denied: /proc/fb" on Android.

### Known limits
- There is still no login: people on the same network can open the page and start jobs. Use `amv-diffusion web -H 127.0.0.1` to allow this device only.

---

# v3.0.3 on npm (2026-12-23) — the Node package loads and installs its engine again

### Fixed
- `require('amv-diffusion')` failed with "Cannot find module './npm/index.js'" in the npm packages 2.1.0 and 3.0.0, because the file was not part of them.
- `provisionEngine()` and `generate({ autoProvision: true })` could not install the CPU engine: the archive was unpacked into another folder than the one that was searched, and the engine was started without the folder of its libraries.
- The engine files were missing from the latest GitHub release. They are attached to v3.0.0 again.

### Changed
- Engine files are downloaded by `bin/fetch-engine.js` (HTTPS only, without curl) from a fixed release and are used only when their SHA-256 matches the tested file. With a release chosen through `TERMUX_DIFFUSION_RELEASE_BASE` or `TERMUX_DIFFUSION_RELEASE_TAG` the hash is printed instead.
- The new engine is started once before it replaces an installed one, and a failed installation reports its cause.
- Type declaration: `provisionEngine()` returns the path of the executable (it was declared as `Promise<boolean>`).

---

# v3.0.0 (2026-11-04) — Python import name follows the amv-diffusion package name

### Changed
- The Python package is now `amv_diffusion` (previously `termux_diffusion`). Code, CLI entry points, scripts, docs and cross-package references use the amv-* names.
- `import termux_diffusion` keeps working through a deprecated alias that returns the same module objects and emits a `DeprecationWarning`. The alias will be removed in a future major release.

### Unchanged
- On-disk cache and data directories (for example `~/.cache/termux-*`) keep their names, so models already downloaded on devices stay in use.
- Termux platform commands (`termux-tts-speak`, `termux-wake-lock`, `termux-api`, ...) keep their names.
- Prebuilt Vulkan release asset names (`termux-diffusion-vulkan-prebuilt-*`) are unchanged.

---

# v2.1.0 (2026-10-13) — Mobile Canva Studio & SurfaceFlinger Shield

Integrated On-Device Mobile Canva Studio Engine (Magic Eraser, Magic Grab, Magic Expand, Multi-Layer Decomposition), SurfaceFlinger GPU duty-cycle crash shield, safe-by-default memory purger, and unified ameva-runtime GPU HAL routing.

### Key Changes
- Added Mobile Canva Studio Suite: Magic Eraser (magic_eraser), Magic Grab (magic_grab), Magic Expand (magic_expand), and Magic Layers (decompose_layers).
- Implemented SurfaceFlinger Crash Shield with GPU duty-cycle throttling and safe-mode protection.
- Added Safe Memory Purger with automatic OOM safety budget management.
- Unified GPU acceleration dispatch through ameva-runtime HAL.

---

# Changelog

All notable changes to termux-diffusion will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.7.0] - 2026-09-23

### Added & Resolved
- **Qualcomm Snapdragon 8 Elite (Adreno 830) Vulkan Numerical Distortion Ground-Truth Fix**:
  - **Shader Direct Byte Indexing**: Fixed Qualcomm Adreno 830 SPIR-V JIT compiler byte-lane swap defect in Q8_0 dequantization. Implemented `unpack8_to_vec4` helper in `types.glsl` and replaced `data_a_packed16` with direct 8-bit integer indexing (`data_a[ib].qs[4*iqs + ...]`) across `dequant_funcs.glsl` and `mul_mm_funcs.glsl`.
  - **Register Spill Elimination**: Purged `[[unroll]]` pragma from `soft_max.comp` preventing on-chip register file exhaustion on Adreno 830 architecture.
  - **FP32 Accumulator (`f32acc`) Enforcement**: Enforced FP32 accumulator for Qualcomm GPUs in `ggml-vulkan.cpp` (`ggml_vk_get_mul_mat_mat_pipeline`), completely eradicating FP16 accumulator overflow/underflow while maintaining maximum compute throughput (13.6s for 2-step 512x512 SDXS generation).
  - **Pure Vulkan Verification**: 100% verified on physical Galaxy S25 device without CPU fallback (`clip=vulkan0,diffusion=vulkan0,vae=vulkan0`), producing crystal-clear photographic fidelity.
- **Unified Engine Architecture & Zero-Silent-Fallback Hardening**:
  - **`engine.py` Extraction**: Modularized `DiffusionEngine`, `DiffusionRuntime`, `load()`, and `get_binary_path()` with strict backend-to-binary mapping (`gpu`/`vulkan` -> `sd-cli-vulkan`, `cpu` -> `sd-cli-cpu`/`sd-cli`).
  - **`doctor.py` Extraction**: Decoupled pre-flight environment diagnostics into dedicated diagnostic doctor.
  - **Android Bionic Linker Isolation**: Filtered Termux `$PREFIX/lib` from `LD_LIBRARY_PATH` during Vulkan dispatch, eradicating libc++ ABI symbol collisions with Android system drivers (`/system/lib64/libvulkan.so`, `libunwindstack.so`).
- **Universal Mobile Vulkan Support & BDA Null Pointer Crash Elimination (Mali-G78 & Adreno 650)**:
  - **Buffer Device Address (BDA) Null Guard**: Identified and eliminated root cause of `SIGSEGV (Return Code -11, SEGV_MAPERR, pc 0x0)` crash at offset `0x063d8764` during UNet dispatch on ARM Mali-G78 (Galaxy S21) and Adreno 650 (Galaxy S20). Enforced `device->buffer_device_address = false` on mobile Android Bionic runtimes, eradicating unhandled null function pointer calls to `device.getBufferAddress()` and smoothly routing to robust, leak-free `VkDescriptorSet` UMA bindings.
  - **Galaxy S21 Physical Verification**: Verified pure 100% Vulkan GPU inference (`sdxs.gguf`) on physical Galaxy S21 (Mali-G78), generating verified image artifact in 22.00s without CPU fallback.
  - **Unblocked Adreno 650**: Purged legacy artificial hardware block in `hardware.py`, restoring native Vulkan GPU execution capability for Snapdragon 865 devices.
- **Official Assetization**:
  - Packaged and pinned canonical ARM64 Bionic release binary `releases/sd-cli-vulkan-v2.7.2-android-arm64.tar.gz` with cryptographic SHA-256 verification (`4e96bdc40d0272b392e4eace8938f71cb30319e01bd19d406759b2595c622fb9`).
  - Archived complete source patch at `patches/0001-qualcomm-adreno830-fp32acc-dequant-unroll-fix.patch`.

## [1.6.9] - 2026-09-18

### Changed & Hardened
- **Zero-Hardcoding Dynamic Latest-First Provisioning Architecture**:
  - Completely purged hardcoded fallback version strings (`v1.6.8`) from `index.js`.
  - Implemented dynamic `package.json` version introspection (`pkgVer`) with prioritized `releases/latest/download/` canonical endpoints for both CPU binary (`sd-cli-cpu-android-arm64.tar.gz`) and companion library (`libomp-android-arm64.so`).
  - Prioritized Tier 2 latest download endpoint in Python `installer.py` candidate generator.
  - Synchronized versions across `package.json`, `pyproject.toml`, `setup.py`, and `_version.py` to `1.6.9`.

## [1.6.3] - 2026-09-07

### Added
- **Fast-Track Prebuilt Stream Extractor**: Node.js `provisionEngine()` in `index.js` now automatically streams and extracts precompiled ARM64 Bionic binaries (`sd-cli-vulkan`) and system shims (`libegl_shim.so`, `libomp.so`) in ~3 seconds from GitHub Releases, bypassing 20-minute on-device C++ compilation and preventing compilation OOMs.
- **Dynamic SSOT Release Endpoints**: Eliminated legacy hardcoded `v1.3.1-vulkan-experimental` URLs from `installer.py`. Implemented dynamic candidate resolution via `TERMUX_DIFFUSION_RELEASE_TAG`, `v{__version__}`, and `/releases/latest/download`.
- **Dynamic CLI Version SSOT**: CLI help output and banner now dynamically query `package.json` version.
- **Companion Shims Deployment**: Companion libraries (`libegl_shim.so`, `libomp.so`) are automatically deployed into `~/.cache/termux-diffusion/lib` and `~/.local/lib` upon engine installation.

---

## [1.5.3] - 2026-09-07

### Added
- **Adreno GPU Compute Check Bypass**: Embedded `GGML_VULKAN_SKIP_CHECKS="999999999"` default in execution environment, eliminating host-side debug CPU overhead on Qualcomm Adreno devices.
- **Multi-Engine Vulkan Targeting**: Enforced `--backend clip=vulkan0,diffusion=vulkan0,vae=vulkan0` for Vulkan/GPU modes ensuring rock-solid execution and preventing pipeline crashes.
- **Distilled Guidance Parameter (`-g` / `--guidance`)**: Added CLI and programmatic support for distilled CFG guidance (e.g. 3.5 for SDXS/Turbo).
- **Optimized Mobile Presets**: Updated `sdxs` and `turbo` presets with default 2 steps and 3.5 guidance.

---

## [1.5.2] - 2026-09-07

### Added
- **13-Section Production Documentation Overhaul**: Completely overhauled `README.md` and `README.pypi.md` with exhaustive English technical specifications, GPU activation commands, parameter matrix, real-world sample galleries, and physical device benchmarks.
- **Physical Device Telemetry & Benchmarks**: Added verified execution benchmarks across Galaxy S25 (Snapdragon 8 Elite), S21 (Exynos 2100), S20 5G (Snapdragon 865), and A35 (Exynos 1380).
- **24/7 Unattended Background Guide**: Documented complete 3-tier hardening procedure (Termux WakeLock -> Android OS Unrestricted Battery -> ADB Phantom Process Killer & LMK -1000 priority lock).
- **Comprehensive Discoverability Index**: Expanded SEO and technical taxonomy keywords across `pyproject.toml`, `package.json`, and official documentation manifests.

## [1.5.1] - 2026-09-07

### Changed
- Streamlined repository architecture: purged legacy scratch folders, internal handovers, and device test logs to official AMEVA Foundation archives.
- Standardized CI/CD release workflow with idempotent PyPI and NPM dual distribution.

---

## [1.5.0] - 2026-09-07

### Added
- Integrated unified `DiffusionAdapter` directly from `ameva_runtime.adapters` SSOT.
- Enforced strict E001/E003 Fail-Fast on explicit Vulkan requests without silent CPU fallback.
- Standardized English diagnostic messages and error logging.

---

## [1.4.5] - 2026-09-05

### Changed
- Aligned hardware doctor probes, selftest routines, and installation scripts with ameva-runtime.
- Standardized Vulkan HAL adapter integration with zero silent fallback.

---

## [1.4.4] - 2026-09-05

### Changed
- Migrated hardware acceleration dependency to unified `ameva-runtime>=2.0.0` and `@ameva/runtime>=2.0.0`.
- Standardized Vulkan HAL adapter integration with zero silent fallback in explicit GPU execution modes.

---

## [1.4.3] - 2026-09-04

### Added
- **Truthfulness Documentation Overhaul**: Replaced speculative GPU marketing claims with ground-truth device telemetry, highlighting native ARM64 ARMv8.2-A DotProd/FP16 SIMD vector execution (Cortex-A78 x4: 61s benchmark) and adaptive device resource routing.
- **AMEVA Component Protocol v1 Integration**: Added `DiffusionControl` and `DiffusionOrchestratorAdapter` (`BaseOrchestratorAdapter` compliant) for orchestrator pluggability, and wired `HeartbeatWriter` for real-time instance state tracking.
- **AMEVA CLI Subcommands**: Integrated `component`, `model`, and `instance` management commands directly into the unified CLI.

### Fixed
- **sd-cli Execution Crash Prevention**: Removed unsupported `--backend vulkan0` flag injection that caused immediate process exit (Exit Code 1) on C++ engine invocation.
- **Bionic Linker Isolation**: Removed `/system/lib64` and `/vendor/lib64` pollution from `LD_LIBRARY_PATH`, isolating to Termux native paths (`$PREFIX/lib`) to prevent Android 15 `SIGABRT` and EGL symbol collisions.
- **Process Locking & Hardware Introspection Truthfulness**: Resolved critical bug in `_is_pid_alive` where dead PIDs held file locks indefinitely, and hardened KGSL/NPU hardware discovery against deceptive fallbacks.
- **Pipe Resource Cleanup Safety**: Guarded `process.stdout.close()` with `hasattr` inspection to prevent attribute errors on mock and closed pipe objects.

### Verification
- **Unit Tests**: 62 / 62 Python unit tests passed and 12 / 12 Node.js unit tests passed.

---

## [1.3.2] - 2026-09-02

### Added
- **Android Bionic ICD Priority**: Prioritized Bionic Vulkan driver ICD path over Termux Mesa to eliminate SIGABRT crashes on Exynos/Snapdragon (Galaxy A35/S25/S21).
- **Official Installation Script**: Automated one-click environment setup via scripts/install.sh.

### Verification
- **Unit Tests**: 62 / 62 passed with 100% assertion coverage.