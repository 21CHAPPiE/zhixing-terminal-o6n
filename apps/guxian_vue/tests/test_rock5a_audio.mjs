/**
 * Tests for src/utils/rock5a_audio.js — Rock5aAudioReceiver
 *
 * Run: node guxian_vue/tests/test_rock5a_audio.mjs
 */

import assert from 'node:assert';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// =========================================================================
// Setup: load the ES module via dynamic import
// =========================================================================

async function loadModule() {
  const modulePath = path.join(__dirname, '..', 'src', 'utils', 'rock5a_audio.js');
  return await import('file://' + modulePath);
}

async function loadVoiceModules() {
  const audioUrl = new URL('../src/utils/rock5a_audio.js', import.meta.url).href;
  const sessionSource = await fs.readFile(
    path.join(__dirname, '..', 'src', 'services', 'rock5aDeviceSession.js'),
    'utf8'
  );
  const sessionUrl = `data:text/javascript;base64,${Buffer.from(sessionSource).toString('base64')}`;
  let voiceSource = await fs.readFile(
    path.join(__dirname, '..', 'src', 'services', 'voiceService.js'),
    'utf8'
  );
  voiceSource = voiceSource
    .replace("from './streamingAsrClient.js'", `from ${JSON.stringify(new URL('../src/services/streamingAsrClient.js', import.meta.url).href)}`)
    .replace(
      "import CryptoJS from 'crypto-js'",
      "const CryptoJS = { HmacSHA256: () => null, enc: { Base64: { stringify: () => '' } } }"
    )
    .replace(
      "import { Rock5aAudioReceiver } from '@/utils/rock5a_audio.js'",
      `import { Rock5aAudioReceiver } from ${JSON.stringify(audioUrl)}`
    )
    .replace(
      "import { getRock5aDeviceSession } from './rock5aDeviceSession.js'",
      `import { getRock5aDeviceSession } from ${JSON.stringify(sessionUrl)}`
    )
    .replace(
      "import { connectionContextToDevice } from './rock5aConnectionContext.js'",
      "const connectionContextToDevice = value => value"
    );
  const voiceUrl = `data:text/javascript;base64,${Buffer.from(voiceSource).toString('base64')}`;
  return {
    session: await import(sessionUrl),
    voice: await import(voiceUrl),
  };
}

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;

  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.CONNECTING;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    if (this.onopen) this.onopen({});
  }

  send(data) {
    this.sent.push(data);
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    if (this.onclose) this.onclose({ code: 1000, reason: '' });
  }
}

// =========================================================================
// Helper: create a valid Int16Array → ArrayBuffer (simulates WebSocket binary frame)
// =========================================================================
function makeAudioFrame(samples) {
  const arr = new Int16Array(samples);
  for (let i = 0; i < samples; i++) {
    arr[i] = Math.floor(Math.sin(i / 10) * 1000);
  }
  return arr.buffer.slice(arr.byteOffset, arr.byteOffset + arr.byteLength);
}

// =========================================================================
// Tests
// =========================================================================

async function runTests() {
  const { Rock5aAudioReceiver } = await loadModule();

  let passed = 0;
  let failed = 0;

  function test(name, fn) {
    try {
      fn();
      passed++;
      console.log(`  ✓ ${name}`);
    } catch (e) {
      failed++;
      console.log(`  ✗ ${name}`);
      console.log(`    ${e.message}`);
    }
  }

  async function testAsync(name, fn) {
    try {
      await fn();
      passed++;
      console.log(`  ✓ ${name}`);
    } catch (e) {
      failed++;
      console.log(`  ✗ ${name}`);
      console.log(`    ${e.stack || e.message}`);
    }
  }

  function assertEqual(actual, expected, msg) {
    assert.strictEqual(actual, expected, msg);
  }

  function assertOk(value, msg) {
    assert.ok(value, msg);
  }

  // =========================================================================
  console.log('\nConstructor & Properties:');

  test('isActive defaults to false', () => {
    const receiver = new Rock5aAudioReceiver();
    assertEqual(receiver.isActive, false);
  });

  test('onFrameReady registers callback', () => {
    const receiver = new Rock5aAudioReceiver();
    let called = false;
    receiver.onFrameReady(() => { called = true; });
    assertEqual(typeof receiver._onFrameReady, 'function');
  });

  // =========================================================================
  console.log('\nstart / stop lifecycle:');

  test('start sets isActive to true', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    assertEqual(receiver.isActive, true);
  });

  test('stop sets isActive to false', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    receiver.stop();
    assertEqual(receiver.isActive, false);
  });

  test('start clears buffer', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    receiver.feed(makeAudioFrame(4096));
    receiver.stop();
    receiver.start();
    assertEqual(receiver._buffer.length, 0, 'Buffer should be empty after start');
  });

  // =========================================================================
  console.log('\nfeed — basic ingestion:');

  test('feed accumulates samples when active', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    receiver.feed(makeAudioFrame(512));
    assertEqual(receiver._buffer.length, 512, 'Should buffer all 512 samples (below 1280 threshold)');
    receiver.stop();
  });

  test('feed ignores data when not active', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.feed(makeAudioFrame(4096));
    assertEqual(receiver._buffer.length, 0, 'Should ignore data when inactive');
  });

  test('feed fires callback when buffer exceeds FRAME_SAMPLES (1280)', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let framesFired = [];
    receiver.onFrameReady((base64) => { framesFired.push(base64); });
    receiver.feed(makeAudioFrame(4096));
    assertEqual(framesFired.length, 3, `Should fire 3 frames, got ${framesFired.length}`);
    assertEqual(receiver._buffer.length, 256, `Should buffer 256 remaining samples, got ${receiver._buffer.length}`);
    for (const b64 of framesFired) {
      assertOk(b64.length > 0, 'Base64 frame should not be empty');
      assertOk(typeof b64 === 'string', 'Base64 frame should be a string');
    }
    receiver.stop();
  });

  test('feed produces valid Int16Array round-trip', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let captured = null;
    receiver.onFrameReady((base64) => {
      const binary = atob(base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
      }
      captured = new Int16Array(bytes.buffer);
    });
    const original = new Int16Array(1280);
    for (let i = 0; i < 1280; i++) {
      original[i] = (i % 100) * 100;
    }
    receiver.feed(original.buffer.slice(original.byteOffset, original.byteOffset + original.byteLength));
    assertOk(captured !== null, 'Callback should have fired');
    assertEqual(captured.length, 1280, 'Should receive 1280 samples back');
    for (let i = 0; i < 1280; i++) {
      assertEqual(captured[i], original[i], `Sample ${i} should match`);
    }
    receiver.stop();
  });

  // =========================================================================
  console.log('\nfeed — multi-chunk accumulation:');

  test('accumulates across multiple small feeds', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let firedCount = 0;
    receiver.onFrameReady(() => { firedCount++; });
    for (let i = 0; i < 4; i++) {
      receiver.feed(makeAudioFrame(512));
    }
    assertEqual(firedCount, 1, 'Should fire 1 frame from 2048 samples');
    assertEqual(receiver._buffer.length, 768, 'Should buffer 768 remaining');
    receiver.stop();
  });

  test('fires multiple frames from large single feed', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let firedCount = 0;
    receiver.onFrameReady(() => { firedCount++; });
    receiver.feed(makeAudioFrame(10000));
    assertEqual(firedCount, 7, `Should fire 7 frames, got ${firedCount}`);
    assertEqual(receiver._buffer.length, 1040, `Should buffer 1040 remainder, got ${receiver._buffer.length}`);
    receiver.stop();
  });

  // =========================================================================
  console.log('\nflush:');

  test('flush sends remaining buffer as final frame', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let firedFrames = [];
    receiver.onFrameReady((b64) => { firedFrames.push(b64); });
    receiver.feed(makeAudioFrame(512));
    assertEqual(firedFrames.length, 0, 'No frame should fire yet');
    receiver.flush();
    assertEqual(firedFrames.length, 1, 'Flush should fire 1 frame with remaining data');
    assertEqual(receiver._buffer.length, 0, 'Buffer should be empty after flush');
    receiver.stop();
  });

  test('flush does nothing when buffer is empty', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    let firedCount = 0;
    receiver.onFrameReady(() => { firedCount++; });
    receiver.flush();
    assertEqual(firedCount, 0, 'Flush with empty buffer should not fire');
    receiver.stop();
  });

  test('flush does nothing when inactive', () => {
    const receiver = new Rock5aAudioReceiver();
    let firedCount = 0;
    receiver.onFrameReady(() => { firedCount++; });
    receiver.flush();
    assertEqual(firedCount, 0, 'No callbacks when inactive');
    assertEqual(receiver._buffer.length, 0, 'Buffer should be empty');
  });

  // =========================================================================
  console.log('\nEdge cases:');

  test('handles zero-length ArrayBuffer', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    receiver.feed(new ArrayBuffer(0));
    assertEqual(receiver._buffer.length, 0, 'Zero-length feed should not change buffer');
    receiver.stop();
  });

  test('handles empty Int16Array (no samples)', () => {
    const receiver = new Rock5aAudioReceiver();
    receiver.start();
    receiver.feed(new Int16Array(0).buffer);
    assertEqual(receiver._buffer.length, 0, 'Empty feed should not change buffer');
    receiver.stop();
  });

  test('multiple start/stop cycles work correctly', () => {
    const receiver = new Rock5aAudioReceiver();
    for (let cycle = 0; cycle < 3; cycle++) {
      receiver.start();
      assertEqual(receiver.isActive, true, `Cycle ${cycle}: should be active after start`);
      receiver.feed(makeAudioFrame(2000));
      receiver.stop();
      assertEqual(receiver.isActive, false, `Cycle ${cycle}: should be inactive after stop`);
      assertEqual(receiver._buffer.length, 0, `Cycle ${cycle}: buffer cleared after stop`);
    }
  });

  console.log('\nVoiceService shared audio channel:');

  await testAsync('connect is idempotent and does not open audio eagerly', async () => {
    const { session: sessionModule, voice: voiceModule } = await loadVoiceModules();
    const sockets = [];
    globalThis.WebSocket = FakeWebSocket;
    const session = new sessionModule.Rock5aDeviceSession({
      webSocketFactory: (url) => {
        const socket = new FakeWebSocket(url);
        sockets.push(socket);
        return socket;
      },
    });
    const voice = new voiceModule.VoiceService({ session });
    const device = { ip: '10.0.0.2' };
    voice.connect(device);
    voice.connect(device);
    assertEqual(sockets.length, 1, 'Only the shared control socket should open');
    assertEqual(session.status.audio, 'idle');
    voice.disconnect();
  });

  await testAsync('TTS sends v2 metadata then PCM over the on-demand audio socket', async () => {
    const { session: sessionModule, voice: voiceModule } = await loadVoiceModules();
    const sockets = [];
    globalThis.WebSocket = FakeWebSocket;
    class FakeAudioContext {
      async decodeAudioData() {
        return {
          sampleRate: 16000,
          getChannelData: () => new Float32Array([0.25, -0.25, 0.5, -0.5]),
        };
      }
      async close() {}
    }
    globalThis.window = {
      AudioContext: FakeAudioContext,
      webkitAudioContext: FakeAudioContext,
    };
    const session = new sessionModule.Rock5aDeviceSession({
      webSocketFactory: (url) => {
        const socket = new FakeWebSocket(url);
        sockets.push(socket);
        return socket;
      },
    });
    const voice = new voiceModule.VoiceService({ session });
    voice.connect({ ip: '10.0.0.2' });
    const sending = voice._sendTTSViaRock5a(new ArrayBuffer(8));
    await Promise.resolve();
    assertEqual(sockets.length, 2, 'Audio should open only when TTS requests it');
    sockets[1].open();
    assertEqual(await sending, true);
    assertEqual(JSON.parse(sockets[1].sent[0]).type, 'tts_meta');
    assertOk(sockets[1].sent[1] instanceof ArrayBuffer, 'Second frame should be PCM binary');
    voice.stopSpeaking();
    voice.disconnect();
    delete globalThis.window;
  });

  await testAsync('a cancelled listening start cannot release the next start audio owner', async () => {
    const { voice: voiceModule } = await loadVoiceModules();
    const owners = new Set();
    let resolveAudioReady;
    const session = {
      getStatus: () => ({
        control: 'connected',
        audio: 'connected',
        freshness: { audio: { fresh: true } },
      }),
      requestAudio(owner) { owners.add(owner); return true; },
      releaseAudio(owner) { owners.delete(owner); },
      waitForChannel: () => new Promise((resolve) => { resolveAudioReady = resolve; }),
      on: () => () => {},
    };
    const voice = new voiceModule.VoiceService(session);
    voice._listeningStartToken = 1;
    const staleStart = voice._startListeningInternal(1);
    const owner = voice._listeningAudioOwner;
    assertEqual(owners.has(owner), true);
    voice.stopListening();
    session.requestAudio(owner); // Simulate the next start acquiring the same logical owner.
    resolveAudioReady({ ok: true, status: session.getStatus() });
    const result = await staleStart;
    assertEqual(result.reason, 'cancelled');
    assertEqual(owners.has(owner), true, 'Stale completion must not release the new request');
    session.releaseAudio(owner);
  });

  // =========================================================================
  console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`);
  if (failed > 0) process.exit(1);
}

runTests().catch(err => {
  console.error('Test runner error:', err);
  process.exit(1);
});
