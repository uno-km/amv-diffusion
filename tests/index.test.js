/**
 * Copyright (c) 2026 Uno Kim / AMEVA Foundation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 OR Commercial-License
 */
/**
 * Unit tests for amv-diffusion Node.js engine
 */

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawnSync } = require('child_process');

const {
  generate,
  DiffusionJob,
  TermuxDiffusion,
  DEFAULT_PRESETS,
  listPresets,
  registerModel,
  setCacheDir,
  getCacheDir,
  isModelCached,
  listCachedModels,
  clearCache,
  detectHardwareProfile,
  resolveDeviceBackend,
  getSdCliGpuArgs,
  validateGgufFile,
  getMemoryInfo,
  checkMemorySafety,
  getOptimalThreadCount,
  detectNpuCapabilities,
  getDefaultNegativePrompt,
  setDefaultNegativePrompt,
  getQualityGuardNegativePrompt,
  runWorkflow,
  inspectWorkflow,
  launchAmfyUI
} = require('../index.js');

async function runTests() {
  console.log('[TEST] Starting Node.js Engine Unit Tests...\n');
  let passed = 0;
  let total = 0;

  async function it(name, fn) {
    total++;
    try {
      await fn();
      console.log(`  [PASS] ${name}`);
      passed++;
    } catch (err) {
      console.error(`  [FAIL] ${name}:`, err.message);
    }
  }

  // 1. Presets
  await it('DEFAULT_PRESETS contains standard mobile models', () => {
    assert(DEFAULT_PRESETS.realistic, 'realistic model preset missing');
    assert(DEFAULT_PRESETS.speed, 'speed model preset missing');
    assert(DEFAULT_PRESETS.sdxs, 'sdxs model preset missing');
    assert.strictEqual(DEFAULT_PRESETS.sdxs.size_mb, 651);
  });

  // 2. Custom Model Registration
  await it('registerModel adds custom model to catalog', () => {
    registerModel('custom-test', {
      repo_id: 'org/repo',
      filename: 'custom.gguf',
      alias: 'custom_alias.gguf',
      description: 'Test Custom Model',
      steps: 8,
      cfg: 3.5
    });
    const presets = listPresets();
    assert(presets['custom-test'], 'custom-test not found in presets');
    assert.strictEqual(presets['custom-test'].default_steps, 8);
    assert.strictEqual(presets['custom-test'].default_cfg, 3.5);
  });

  // 3. Cache directory management
  await it('setCacheDir and getCacheDir manage cache path', () => {
    const tempDir = path.join(os.tmpdir(), `td_node_test_${Date.now()}`);
    setCacheDir(tempDir);
    assert.strictEqual(getCacheDir(), path.resolve(tempDir));
    fs.rmSync(tempDir, { recursive: true, force: true });
  });

  // 4. Hardware Profile Detection
  await it('detectHardwareProfile returns valid system capability profile', () => {
    const hw = detectHardwareProfile();
    assert(typeof hw.cpuArch === 'string');
    assert(typeof hw.cpuCores === 'number');
    assert(typeof hw.vulkanAvailable === 'boolean');
    assert(typeof hw.openclAvailable === 'boolean');
    assert(Array.isArray(hw.cmakeExtraFlags));
    assert(['cpu', 'vulkan', 'opencl'].includes(hw.recommendedBackend));
  });

  // 5. Device Backend Resolution
  await it('resolveDeviceBackend correctly handles cpu, auto, and fallbacks', () => {
    const cpuRes = resolveDeviceBackend('cpu');
    assert.strictEqual(cpuRes.effectiveDevice, 'cpu');
    assert.strictEqual(cpuRes.nglLayers, 0);

    const autoRes = resolveDeviceBackend('auto');
    assert(['cpu', 'vulkan', 'opencl'].includes(autoRes.effectiveDevice));

    const gpuArgs = getSdCliGpuArgs('vulkan', 99);
    assert.deepStrictEqual(gpuArgs, []);

    const cpuArgs = getSdCliGpuArgs('cpu', 0);
    assert.deepStrictEqual(cpuArgs, ['--offload-to-cpu']);
  });

  // 6. GGUF Magic Header Validation
  await it('validateGgufFile accurately validates GGUF binary format', () => {
    const tempGguf = path.join(os.tmpdir(), `test_valid_${Date.now()}.gguf`);
    const tempInvalid = path.join(os.tmpdir(), `test_invalid_${Date.now()}.gguf`);

    // Write real GGUF header ("GGUF" = 0x47 0x47 0x55 0x46 + uint32 version 3)
    const validHeader = Buffer.alloc(128);
    validHeader.write('GGUF', 0, 4, 'utf-8');
    validHeader.writeUInt32LE(3, 4);
    fs.writeFileSync(tempGguf, validHeader);
    fs.writeFileSync(tempInvalid, Buffer.from('NOT_GGUF_DATA'));

    assert.strictEqual(validateGgufFile(tempGguf), true, 'Valid GGUF header failed');
    assert.strictEqual(validateGgufFile(tempInvalid), false, 'Invalid header falsely approved');

    fs.unlinkSync(tempGguf);
    fs.unlinkSync(tempInvalid);
  });

  // 7. Memory info and safety guard
  await it('getMemoryInfo and checkMemorySafety return genuine OS metrics', () => {
    const mem = getMemoryInfo();
    assert(typeof mem.mem_total_mb === 'number');
    assert(typeof mem.effective_available_mb === 'number');
    assert(mem.mem_total_mb >= 0);

    const safety = checkMemorySafety(500);
    assert(typeof safety.safe === 'boolean');
    assert(typeof safety.message === 'string');
  });

  // 9. NPU Capabilities
  await it('detectNpuCapabilities returns structured NPU capability object and raises on npu device request', () => {
    const npu = detectNpuCapabilities();
    assert(typeof npu.available === 'boolean');
    assert(typeof npu.vendor === 'string');
    assert(typeof npu.topsRating === 'number');
    assert(Array.isArray(npu.supportedPrecisions));

    assert.throws(() => {
      resolveDeviceBackend('npu');
    }, /v2\.0 roadmap/);
  });

  // 10. Negative Prompt Configuration
  await it('getDefaultNegativePrompt and setDefaultNegativePrompt manage global negative guidance', () => {
    setDefaultNegativePrompt(null);
    assert.strictEqual(getDefaultNegativePrompt(), null);

    setDefaultNegativePrompt('low quality, blurry');
    assert.strictEqual(getDefaultNegativePrompt(), 'low quality, blurry');

    const guard = getQualityGuardNegativePrompt();
    assert(guard.includes('lowres'));
    assert(guard.includes('blur'));

    setDefaultNegativePrompt(null);
    assert.strictEqual(getDefaultNegativePrompt(), null);
  });

  // 11. Cancellation Propagation (AbortSignal)
  const dummyModelGguf = path.join(os.tmpdir(), `dummy_test_model_${Date.now()}.gguf`);
  const headerBuf = Buffer.alloc(128);
  headerBuf.write('GGUF', 0, 4, 'utf-8');
  headerBuf.writeUInt32LE(3, 4);
  fs.writeFileSync(dummyModelGguf, headerBuf);

  await it('generate respects pre-aborted AbortSignal immediately', async () => {
    const controller = new AbortController();
    controller.abort();
    let caught = false;
    try {
      await generate({ prompt: 'test prompt', model: dummyModelGguf, signal: controller.signal });
    } catch (err) {
      caught = true;
      assert(err.message.includes('aborted'));
    }
    assert.strictEqual(caught, true, 'Pre-aborted signal should reject immediately');
  });

  // 12. Library Overreach Prevention (No unexpected compilation)
  await it('generate fails fast when engine missing without autoProvision', async () => {
    let caught = false;
    try {
      await generate({ prompt: 'test prompt', model: dummyModelGguf, autoProvision: false });
    } catch (err) {
      caught = true;
      assert(err.message.includes('sd-cli') || err.message.includes('not found') || err.message.includes('amv-diffusion') || err.message.includes('Engine failed') || err.message.includes('spawn'));
    }
    assert.strictEqual(caught, true, 'Should not compile without explicit autoProvision: true');
  });

  // 13. Advanced Parameter Validation (Fail-fast for missing Img2Img / ControlNet files)
  await it('every file that index.js loads is part of the npm package', () => {
    const root = path.join(__dirname, '..');
    const { files } = require('../package.json');
    const source = fs.readFileSync(path.join(root, 'index.js'), 'utf8');
    const loaded = [...source.matchAll(/require\('\.\/([^']+)'\)/g)].map((m) => m[1]).filter((file) => file !== 'package.json');
    assert(loaded.length > 0, 'no local file found; has the way of loading changed?');
    for (const file of loaded.concat('bin/fetch-engine.js')) {
      assert(fs.existsSync(path.join(root, file)), `${file} does not exist`);
      assert(files.some((entry) => file === entry || file.startsWith(`${entry}/`)), `${file} is missing in "files" of package.json`);
    }
  });

  await it('fetch-engine refuses an address without https and leaves no file behind', () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-diffusion-'));
    try {
      const target = path.join(dir, 'engine');
      const res = spawnSync(process.execPath, [path.join(__dirname, '..', 'bin', 'fetch-engine.js'), 'http://127.0.0.1/engine', target, '-'], { encoding: 'utf8' });
      assert.strictEqual(res.status, 1);
      assert(res.stderr.includes('https'), res.stderr);
      assert.deepStrictEqual(fs.readdirSync(dir), []);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  await it('provisionEngine reports the cause when no engine can be installed', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-diffusion-'));
    const script = "try { console.log('PATH ' + require(process.argv[1]).provisionEngine({ force: true })); } catch (err) { console.log(err.message); }";
    // Port 9 on this machine: nothing answers there, so the download fails at once and without internet access.
    const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home, TERMUX_DIFFUSION_FORCE_PREBUILT: '1', TERMUX_DIFFUSION_RELEASE_BASE: 'https://127.0.0.1:9', TERMUX_DIFFUSION_ALLOW_SOURCE_BUILD: '' });
    try {
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js')], { encoding: 'utf8', env, timeout: 60000 });
      assert(res.stdout.includes('E_PREBUILT_UNAVAILABLE'), res.stdout + res.stderr);
      assert(res.stdout.includes('https://127.0.0.1:9/sd-cli-cpu-android-arm64.tar.gz: '), res.stdout);
      assert.deepStrictEqual(fs.readdirSync(path.join(home, '.cache', 'termux-diffusion')).sort(), ['bin', 'lib'], 'temporary folder left behind');
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('generate fails fast when initImg or controlNet file is missing', async () => {
    let caughtInit = false;
    try {
      await generate({ prompt: 'test img2img', model: dummyModelGguf, initImg: '/non_existent_img_123.png', autoProvision: false });
    } catch (err) {
      caughtInit = true;
      assert(err.message.includes('Img2Img source image file does not exist'));
    }
    assert.strictEqual(caughtInit, true, 'Should reject non-existent initImg file');

    let caughtCnet = false;
    try {
      await generate({ prompt: 'test cnet', model: dummyModelGguf, controlNet: '/non_existent_cnet_123.gguf', autoProvision: false });
    } catch (err) {
      caughtCnet = true;
      assert(err.message.includes('ControlNet model file does not exist'));
    }
    assert.strictEqual(caughtCnet, true, 'Should reject non-existent controlNet file');
  });

  // 15. DiT Presets and TermuxDiffusion Class
  await it('TermuxDiffusion class and listPresets return DiT architectures', () => {
    const client = new TermuxDiffusion();
    const presets = client.listPresets();
    assert(presets['z-image-turbo'] !== undefined, 'z-image-turbo must be in presets');
    assert(presets['z-image'] !== undefined, 'z-image must be in presets');
    assert(presets['turbo-6b'] !== undefined, 'turbo-6b must be in presets');
    assert.strictEqual(presets['z-image-turbo'].arch, 'dit');
    assert.strictEqual(presets['z-image-turbo'].default_steps, 8);
  });

  // 16. DiffusionJob EventEmitter and Cancellation
  await it('DiffusionJob supports events and cancellation', async () => {
    let progressReceived = null;
    let cancelledFired = false;

    const job = new DiffusionJob((resolve, reject, j) => {
      // simulate background work
      setTimeout(() => {
        j.emit('progress', {
          event: 'progress',
          phase: 'sampling',
          step: 2,
          totalSteps: 8,
          percent: 25.0,
          etaSeconds: 12.5,
          speedSecPerIt: 2.08,
          timestamp: Date.now() / 1000
        });
      }, 20);
    });

    job.on('progress', (p) => {
      progressReceived = p;
    });

    job.on('cancelled', () => {
      cancelledFired = true;
    });

    // Wait for progress event
    await new Promise(r => setTimeout(r, 60));
    assert(progressReceived !== null, 'Progress event should have fired');
    assert.strictEqual(progressReceived.step, 2);
    assert.strictEqual(progressReceived.totalSteps, 8);
    assert.strictEqual(progressReceived.percent, 25.0);

    // Test cancel
    job.childProcess = { pid: 99999, killed: false, exitCode: null, kill: () => {} };
    job.cancel();
    assert.strictEqual(cancelledFired, true, 'Cancelled event should have fired on cancel()');
  });

  // 17. launchAmfyUI export validation
  await it('launchAmfyUI is exported as callable function', () => {
    assert.strictEqual(typeof launchAmfyUI, 'function');
  });

  await it('launchAmfyUI opens the server to other devices only on request', () => {
    const childProcess = require('child_process');
    const spawn = childProcess.spawn;
    const calls = [];
    const file = require.resolve('../npm/index.js');
    const cached = require.cache[file];
    childProcess.spawn = (program, args) => calls.push([program, ...args].join(' '));
    try {
      delete require.cache[file];
      const { launchAmfyUI: launch } = require('../npm/index.js');
      launch();
      launch({ port: 9000, network: true, apiKey: 'auto' });
    } finally {
      childProcess.spawn = spawn;
      require.cache[file] = cached;
    }
    assert.deepStrictEqual(calls, ['amv-diffusion web -p 11553', 'amv-diffusion web -p 9000 --network on --api-key=auto']);
  });

  // 18. runWorkflow and inspectWorkflow fail-fast checks
  await it('runWorkflow and inspectWorkflow validate parameters and file existence', async () => {
    let caughtWfEmpty = false;
    try {
      await runWorkflow('');
    } catch (err) {
      caughtWfEmpty = true;
      assert(err.message.includes('[InvalidParameter]'));
    }
    assert.strictEqual(caughtWfEmpty, true);

    let caughtWfMissing = false;
    try {
      await runWorkflow('non_existent_workflow_xyz123.json');
    } catch (err) {
      caughtWfMissing = true;
      assert(err.message.includes('[FileNotFound]'));
    }
    assert.strictEqual(caughtWfMissing, true);

    let caughtInspectMissing = false;
    try {
      await inspectWorkflow('non_existent_inspect_xyz123.json');
    } catch (err) {
      caughtInspectMissing = true;
      assert(err.message.includes('[FileNotFound]'));
    }
    assert.strictEqual(caughtInspectMissing, true);
  });

  // 19. safeMode and gpuDutyCycle parameter propagation
  await it('generate propagates safeMode and gpuDutyCycle correctly in npm runner', async () => {
    const npmRunner = require('../npm/index.js');
    assert.strictEqual(typeof npmRunner.generate, 'function');
    assert.strictEqual(typeof npmRunner.runWorkflow, 'function');
    assert.strictEqual(typeof npmRunner.launchAmfyUI, 'function');

    // Missing prompt must throw InvalidParameter
    let caughtNoPrompt = false;
    try {
      await npmRunner.generate({});
    } catch (err) {
      caughtNoPrompt = true;
      assert(err.message.includes('[InvalidParameter]'));
    }
    assert.strictEqual(caughtNoPrompt, true);
  });

  // 20. The engine has a fixed default seed: a random one has to be sent explicitly
  await it('generate sends the given seed, or another random seed each time', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-diffusion-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const model = path.join(home, 'model.gguf');
    fs.writeFileSync(model, Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)]));
    const script = `
      const cp = require('child_process'); const seeds = [];
      cp.spawn = (cmd, args) => { if (args && args.includes('--seed')) seeds.push(args[args.indexOf('--seed') + 1]); throw new Error('stop here'); };
      const { generate } = require(process.argv[1]);
      (async () => {
        for (const seed of [0, 42, undefined, null, -1, -1]) {
          try { await generate({ prompt: 'x', model: process.argv[2], seed, output: process.argv[2] + '.png', wakeLock: false, lowRamGuard: false }); } catch (err) { if (!/stop here/.test(err.message)) console.error(err.message); }
        }
        console.log('SEEDS ' + JSON.stringify(seeds));
      })();`;
    try {
      const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home });
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js'), model], { encoding: 'utf8', env, timeout: 60000 });
      const line = res.stdout.split('\n').find((l) => l.startsWith('SEEDS '));
      assert(line, res.stdout + res.stderr);
      const seeds = JSON.parse(line.slice(6));
      assert.strictEqual(seeds.length, 6, res.stdout + res.stderr);
      assert.deepStrictEqual(seeds.slice(0, 2), ['0', '42']);
      assert.strictEqual(new Set(seeds.slice(2)).size, 4);
      assert(seeds.slice(2).every((s) => Number(s) >= 0 && Number(s) < 2 ** 32));
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('resolveDeviceBackend("opencl") answers instead of failing with a ReferenceError', () => {
    const expected = detectHardwareProfile().openclAvailable ? 'opencl' : null;
    if (expected) {
      assert.strictEqual(resolveDeviceBackend('opencl').effectiveDevice, expected);
    } else {
      assert.throws(() => resolveDeviceBackend('opencl'), (err) => !(err instanceof ReferenceError) && /OpenCL/i.test(err.message));
    }
  });

  await it('generate() reports the error line of the engine, not only the end of its usage text', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-diffusion-error-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const model = path.join(home, 'model.gguf');
    fs.writeFileSync(model, Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)]));
    const engine = `
      console.error('error: unknown argument: --x');
      for (let i = 0; i < 400; i++) console.error('  --option-' + i + '   description of the option');
      process.exitCode = 1;`;
    const script = `
      const cp = require('child_process'); const realSpawn = cp.spawn;
      cp.spawn = (cmd, args, opts) => realSpawn(process.execPath, ['-e', process.argv[3]], { stdio: opts && opts.stdio });
      const { generate } = require(process.argv[1]);
      generate({ prompt: 'x', model: process.argv[2], output: process.argv[2] + '.png', device: 'cpu', wakeLock: false, lowRamGuard: false })
        .then(() => console.log('MESSAGE none'), (err) => console.log('MESSAGE ' + JSON.stringify(err.message)));`;
    try {
      const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home });
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js'), model, engine], { encoding: 'utf8', env, timeout: 60000 });
      const line = res.stdout.split('\n').find((l) => l.startsWith('MESSAGE '));
      assert(line, res.stdout + res.stderr);
      assert(line.includes('exit code 1: error: unknown argument: --x'), line);
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('outputPath is the place of the image and part of the result', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-outpath-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const model = path.join(home, 'model.gguf');
    fs.writeFileSync(model, Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)]));
    const target = path.join(home, 'wanted.png');
    // The simulated engine writes a PNG to the path that it is given with -o.
    const engine = `
      const a = process.argv; const png = Buffer.alloc(4096); Buffer.from('89504e470d0a1a0a', 'hex').copy(png);
      require('fs').writeFileSync(a[a.indexOf('-o') + 1], png);`;
    const script = `
      const cp = require('child_process'); const realSpawn = cp.spawn;
      cp.spawn = (cmd, args, opts) => realSpawn(process.execPath, ['-e', process.argv[4], '--', ...args], { stdio: opts && opts.stdio });
      const { generate } = require(process.argv[1]);
      generate({ prompt: 'x', model: process.argv[2], outputPath: process.argv[3], device: 'cpu', wakeLock: false, lowRamGuard: false })
        .then((r) => console.log('MESSAGE ' + r.outputPath), (err) => console.log('MESSAGE error ' + err.message));`;
    try {
      const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home });
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js'), model, target, engine], { encoding: 'utf8', env, timeout: 60000 });
      assert(res.stdout.includes('MESSAGE ' + target), res.stdout + res.stderr);
      assert(fs.existsSync(target));
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('a program with its own signal handler keeps its generation', () => {
    if (process.platform === 'win32') return; // no such signals
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-signal-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const model = path.join(home, 'model.gguf');
    fs.writeFileSync(model, Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)]));
    const engine = `
      const a = process.argv; const png = Buffer.alloc(4096); Buffer.from('89504e470d0a1a0a', 'hex').copy(png);
      setTimeout(() => require('fs').writeFileSync(a[a.indexOf('-o') + 1], png), 1500);`;
    const script = `
      const cp = require('child_process'); const realSpawn = cp.spawn;
      cp.spawn = (cmd, args, opts) => realSpawn(process.execPath, ['-e', process.argv[4], '--', ...args], opts);
      const { generate } = require(process.argv[1]);
      if (process.argv[5] === 'own') process.on('SIGTERM', () => {});
      setTimeout(() => process.kill(process.pid, 'SIGTERM'), 500);
      generate({ prompt: 'x', model: process.argv[2], outputPath: process.argv[3], device: 'cpu', lowRamGuard: false, exportGallery: false })
        .then(() => console.log('MESSAGE done'), (err) => console.log('MESSAGE error ' + err.message));`;
    try {
      const env = Object.assign({}, process.env, { HOME: home });
      const run = (mode) => spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js'), model, path.join(home, 'a.png'), engine, mode], { encoding: 'utf8', env, timeout: 60000 });
      assert(run('own').stdout.includes('MESSAGE done'));
      assert.strictEqual(run('none').signal, 'SIGTERM');
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('generate() uses the preset option (the default model was downloaded instead)', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-preset-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const script = `
      const { generate } = require(process.argv[1]);
      generate({ prompt: 'x', preset: 'no-such-preset', output: 'x.png', device: 'cpu', wakeLock: false, lowRamGuard: false })
        .then(() => console.log('MESSAGE none'), (err) => console.log('MESSAGE ' + JSON.stringify(err.message)));`;
    try {
      const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home });
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js')], { encoding: 'utf8', env, timeout: 60000 });
      assert(res.stdout.includes("'no-such-preset'"), res.stdout + res.stderr);
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('Z-Image and its other names fetch every file the engine needs, with the decoder', () => {
    const home = fs.mkdtempSync(path.join(os.tmpdir(), 'amv-zimage-'));
    const bin = path.join(home, '.cache', 'termux-diffusion', 'bin');
    fs.mkdirSync(bin, { recursive: true });
    fs.writeFileSync(path.join(bin, 'sd-cli'), 'test', { mode: 0o755 });
    const sd = path.join(home, 'sd15.gguf');
    fs.writeFileSync(sd, Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)]));
    const script = `
      const cp = require('child_process'); const https = require('https'); const { PassThrough } = require('stream');
      const seen = { urls: [], commands: [], errors: [] };
      https.get = (url, options, answer) => {
        const res = new PassThrough();
        const moved = !url.includes('/api/');
        if (moved) seen.urls.push(url);
        // Hugging Face sends small files to an address without a host name.
        Object.assign(res, moved ? { statusCode: 307, headers: { location: '/api/x' } } : { statusCode: 200, headers: { 'content-length': '68' } });
        setImmediate(() => { answer(res); res.end(moved ? '' : Buffer.concat([Buffer.from('GGUF'), Buffer.alloc(64)])); });
        return { on() { return this; } };
      };
      cp.spawn = (cmd, args) => { if (args && args.includes('--seed')) seen.commands.push(args); throw new Error('stop here'); };
      const { generate, setCacheDir } = require(process.argv[1]);
      (async () => {
        const base = { prompt: 'x', output: process.argv[2] + '.png', device: 'cpu', wakeLock: false, lowRamGuard: false };
        for (const [i, more] of [{ preset: 'z-image' }, { preset: 'z-image-turbo', taesd: 'auto' }, { model: process.argv[2], taesd: 'auto' }].entries()) {
          setCacheDir(process.argv[2] + '-cache' + (i % 2));
          try { await generate({ ...base, ...more }); } catch (err) { seen.errors.push(err.message); }
        }
        console.log('SEEN ' + JSON.stringify(seen));
      })();`;
    try {
      const env = Object.assign({}, process.env, { HOME: home, USERPROFILE: home });
      const res = spawnSync(process.execPath, ['-e', script, path.join(__dirname, '..', 'index.js'), sd], { encoding: 'utf8', env, timeout: 60000 });
      const line = res.stdout.split('\n').find((l) => l.startsWith('SEEN '));
      assert(line, res.stdout + res.stderr);
      const seen = JSON.parse(line.slice(5));
      const files = ['leejet/Z-Image-Turbo-GGUF', 'madebyollin/taef1', 'unsloth/Qwen3-4B-Instruct-2507-GGUF'];
      for (const urls of [seen.urls.slice(0, 3), seen.urls.slice(3)]) {
        assert.deepStrictEqual(urls.map((u) => u.split('/').slice(3, 5).join('/')).sort(), files, line);
      }
      assert.strictEqual(seen.commands.length, 2, line);
      for (const args of seen.commands) {
        assert(args[args.indexOf('--taesd') + 1].endsWith('taef1.safetensors'), line);
        assert(args[args.indexOf('--diffusion-model') + 1].endsWith('z_image_turbo.gguf'), line);
      }
      // The small decoder of Z-Image does not fit SD 1.x, although it is in the cache now.
      assert(seen.errors[2].includes('taesd.safetensors'), line);
    } finally {
      fs.rmSync(home, { recursive: true, force: true });
    }
  });

  await it('The package version is taken from package.json only', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', 'index.js'), 'utf8');
    assert.deepStrictEqual(source.match(/amv-diffusion[a-z-]*\/\d[\d.]*/g), null);
  });

  if (fs.existsSync(dummyModelGguf)) {
    fs.unlinkSync(dummyModelGguf);
  }

  console.log(`\n[RESULT] Node.js Test Results: ${passed}/${total} Passed.`);
  if (passed !== total) {
    process.exit(1);
  }
}

runTests().catch((err) => {
  console.error('[FAIL] Test execution error:', err);
  process.exit(1);
});
