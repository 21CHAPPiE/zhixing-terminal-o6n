import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

async function loadModule() {
  const source = await fs.readFile(
    path.join(__dirname, '..', 'src', 'services', 'rock5aDeviceSession.js'),
    'utf8'
  );
  const sessionUrl = `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
  const healthSource = await fs.readFile(
    path.join(
      __dirname,
      '..',
      'src',
      'components',
      'siri-interface',
      'services',
      'ConnectionHealthMonitor.js'
    ),
    'utf8'
  );
  const linkedHealthSource = healthSource.replace(
    /import\s*\{\s*buildRock5aWsUrl,\s*getRock5aDeviceSession,\s*\}\s*from\s*['"][^'"]+rock5aDeviceSession\.js['"];/,
    `import { buildRock5aWsUrl, getRock5aDeviceSession } from ${JSON.stringify(sessionUrl)};`
  );
  const healthUrl = `data:text/javascript;base64,${Buffer.from(linkedHealthSource).toString('base64')}`;
  return {
    ...await import(sessionUrl),
    ...await import(healthUrl),
  };
}

class FakeWebSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;

  constructor(url) {
    this.url = url;
    this.readyState = FakeWebSocket.CONNECTING;
    this.sent = [];
    this.binaryType = '';
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    if (this.onopen) this.onopen({});
  }

  receive(data) {
    if (this.onmessage) this.onmessage({ data });
  }

  send(data) {
    if (this.readyState !== FakeWebSocket.OPEN) throw new Error('socket is not open');
    this.sent.push(data);
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    if (this.onclose) this.onclose({ code: 1000, reason: '' });
  }

  remoteClose(reason = '', code = 1006) {
    this.readyState = FakeWebSocket.CLOSED;
    if (this.onclose) this.onclose({ code, reason });
  }
}

function createHarness(Rock5aDeviceSession, overrides = {}) {
  const sockets = [];
  const timeouts = [];
  const intervals = [];
  let now = 1000;

  const session = new Rock5aDeviceSession({
    now: () => now,
    webSocketFactory: (url) => {
      const socket = new FakeWebSocket(url);
      sockets.push(socket);
      return socket;
    },
    setTimeoutFn: (fn, delay) => {
      const timer = { fn, delay, cancelled: false };
      timeouts.push(timer);
      return timer;
    },
    clearTimeoutFn: (timer) => { if (timer) timer.cancelled = true; },
    setIntervalFn: (fn, delay) => {
      const timer = { fn, delay, cancelled: false };
      intervals.push(timer);
      return timer;
    },
    clearIntervalFn: (timer) => { if (timer) timer.cancelled = true; },
    reconnectBaseDelayMs: 100,
    reconnectMaxDelayMs: 1000,
    ...overrides,
  });

  return {
    session,
    sockets,
    timeouts,
    intervals,
    setNow(value) { now = value; },
    advance(ms) { now += ms; },
    async runTimeout(index) {
      const timer = timeouts[index];
      if (!timer || timer.cancelled) return;
      timer.cancelled = true;
      await timer.fn();
    },
  };
}

async function runTests() {
  const mod = await loadModule();
  const {
    Rock5aDeviceSession,
    buildRock5aWsUrl,
    createRock5aPingMessage,
    isRock5aPongMessage,
    ConnectionHealthMonitor,
    deviceFromTarget,
  } = mod;

  globalThis.WebSocket = FakeWebSocket;
  let passed = 0;
  let failed = 0;

  async function test(name, fn) {
    try {
      await fn();
      passed += 1;
      console.log(`  ✓ ${name}`);
    } catch (error) {
      failed += 1;
      console.log(`  ✗ ${name}`);
      console.log(`    ${error.stack || error.message}`);
    }
  }

  console.log('\nRock5aDeviceSession:');

  await test('builds compatible URLs without a token', () => {
    delete globalThis.window;
    assert.equal(buildRock5aWsUrl({ ip: '192.168.1.8' }), 'ws://192.168.1.8:8770');
    assert.equal(buildRock5aWsUrl({ ip: '192.168.1.8' }, 'audio'), 'ws://192.168.1.8:8771');
  });

  await test('uses device token before terminalPairToken', () => {
    globalThis.window = { localStorage: { getItem: () => 'stored token' } };
    assert.equal(
      buildRock5aWsUrl({ ip: '10.0.0.5', token: 'device token' }),
      'ws://10.0.0.5:8770?token=device%20token'
    );
    assert.equal(
      buildRock5aWsUrl({ ip: '10.0.0.5' }, 'audio'),
      'ws://10.0.0.5:8771?token=stored%20token'
    );
    delete globalThis.window;
  });

  await test('shares exactly one control socket across consumers', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'gesture');
    h.session.acquire({ ip: '10.0.0.2' }, 'voice');
    assert.equal(h.sockets.length, 1);
    h.session.disconnectAll();
  });

  await test('keeps the shared control socket until the last consumer releases it', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'gesture');
    h.session.acquire({ ip: '10.0.0.2' }, 'voice');
    const control = h.sockets[0];
    h.session.release('voice');
    assert.equal(control.readyState, FakeWebSocket.CONNECTING);
    assert.equal(h.session.device.ip, '10.0.0.2');
    h.session.release('gesture');
    assert.equal(control.readyState, FakeWebSocket.CLOSED);
    assert.equal(h.session.device, null);
  });

  await test('switches all requested channels atomically when the device changes', () => {
    const h = createHarness(Rock5aDeviceSession);
    const changes = [];
    h.session.on('deviceChanged', (event) => changes.push(event));
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    const oldControl = h.sockets[0];
    const oldAudio = h.sockets[1];
    h.session.acquire({ ip: '10.0.0.9' }, 'gesture');
    assert.equal(oldControl.readyState, FakeWebSocket.CLOSED);
    assert.equal(oldAudio.readyState, FakeWebSocket.CLOSED);
    assert.equal(h.sockets.length, 4);
    assert.equal(h.sockets[2].url, 'ws://10.0.0.9:8770');
    assert.equal(h.sockets[3].url, 'ws://10.0.0.9:8771');
    assert.equal(changes.at(-1).previous.ip, '10.0.0.2');
    assert.equal(changes.at(-1).device.ip, '10.0.0.9');
    h.session.disconnectAll();
  });

  await test('opens audio only while at least one consumer requests it', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    assert.equal(h.sockets.length, 1);
    assert.equal(h.session.status.audio, 'idle');
    assert.equal(h.session.requestAudio('listener-a'), true);
    assert.equal(h.session.requestAudio('listener-b'), true);
    assert.equal(h.sockets.length, 2);
    h.sockets[1].open();
    h.session.releaseAudio('listener-a');
    assert.equal(h.session.status.audio, 'connected');
    h.session.releaseAudio('listener-b');
    assert.equal(h.session.status.audio, 'idle');
    assert.equal(h.sockets[1].readyState, FakeWebSocket.CLOSED);
    h.session.disconnectAll();
  });

  await test('does not report the requested audio channel ready before it opens', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    h.sockets[0].open();
    const status = h.session.status;
    assert.equal(status.control, 'connected');
    assert.equal(status.audio, 'connecting');
    assert.equal(status.ready, false);
    assert.equal(status.freshness.audio.fresh, false);
    h.session.disconnectAll();
  });

  await test('reports ready only after the control handshake is received', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    assert.equal(h.session.status.connected, true);
    assert.equal(h.session.status.ready, false);
    h.sockets[0].receive(JSON.stringify({
      type: 'connected',
      protocol_version: '2.0',
      server: 'rock5a',
      device_id: 'terminal-1',
      capabilities: { gesture: true },
    }));
    assert.equal(h.session.status.ready, true);
    assert.equal(h.session.status.protocolVersion, '2.0');
    assert.equal(h.session.status.serverInfo.deviceId, 'terminal-1');
    assert.equal(h.session.status.serverInfo.capabilities.gesture, true);
    h.session.disconnectAll();
  });

  await test('marks audio fresh only after a binary frame arrives', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    h.sockets[1].open();
    assert.equal(h.session.status.freshness.audio.fresh, false);
    h.sockets[1].receive(new ArrayBuffer(32));
    assert.equal(h.session.status.freshness.audio.fresh, true);
    assert.equal(h.session.status.freshness.audio.lastFrameAt, 1000);
    h.session.disconnectAll();
  });

  await test('records the audio handshake without treating it as microphone audio', () => {
    const h = createHarness(Rock5aDeviceSession);
    let audioChunks = 0;
    h.session.on('audioChunk', () => { audioChunks += 1; });
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    h.sockets[1].open();
    h.sockets[1].receive(JSON.stringify({
      type: 'audio_connected',
      protocol_version: '2.0',
      sample_rate: 16000,
      channels: 1,
    }));
    assert.equal(audioChunks, 0);
    assert.equal(h.session.status.freshness.audio.fresh, false);
    assert.equal(h.session.status.audioServerInfo.sampleRate, 16000);
    h.session.disconnectAll();
  });

  await test('keeps audio alive when the control channel drops', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    const control = h.sockets[0];
    const audio = h.sockets[1];
    control.open();
    audio.open();
    control.remoteClose();
    assert.equal(h.session.status.control, 'reconnecting');
    assert.equal(h.session.status.audio, 'connected');
    assert.equal(audio.readyState, FakeWebSocket.OPEN);
    h.session.disconnectAll();
  });

  await test('reconnects audio independently without changing control state', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'voice', { audio: true });
    h.sockets[0].open();
    h.sockets[1].open();
    h.sockets[1].remoteClose('audio lost');
    assert.equal(h.session.status.control, 'connected');
    assert.equal(h.session.status.audio, 'reconnecting');
    assert.equal(h.session.status.error.audio, 'audio lost');
    assert.equal(h.timeouts[0].delay, 100);
    h.session.disconnectAll();
  });

  await test('uses exponential reconnect delays per channel', async () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].remoteClose();
    assert.equal(h.timeouts[0].delay, 100);
    await h.runTimeout(0);
    h.sockets[1].remoteClose();
    assert.equal(h.timeouts[1].delay, 200);
    h.session.disconnectAll();
  });

  await test('does not reset backoff merely because a reconnecting socket opened', async () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    h.sockets[0].remoteClose();
    assert.equal(h.timeouts[0].delay, 100);
    await h.runTimeout(0);
    h.sockets[1].open();
    h.sockets[1].remoteClose();
    assert.equal(h.timeouts[1].delay, 200);
    h.session.disconnectAll();
  });

  await test('runs rediscovery hook before reconnect and adopts a new IP', async () => {
    let rediscoveryCalls = 0;
    const h = createHarness(Rock5aDeviceSession, {
      rediscoverAfterAttempts: 1,
      rediscover: async () => {
        rediscoveryCalls += 1;
        return { found: true, devices: [{ ip: '10.0.0.9', name: 'terminal' }] };
      },
    });
    h.session.acquire({ ip: '10.0.0.2', name: 'terminal' }, 'control');
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({
      type: 'data',
      topic: 'device/rock5a/status',
      payload: { fps: 20 },
    }));
    h.sockets[0].remoteClose();
    await h.runTimeout(0);
    assert.equal(rediscoveryCalls, 1);
    assert.equal(h.session.device.ip, '10.0.0.9');
    assert.equal(h.sockets[1].url, 'ws://10.0.0.9:8770');
    assert.equal(h.session.status.terminalStatus, null);
    assert.equal(h.session.status.freshness.terminalStatus.fresh, false);
    h.session.disconnectAll();
  });

  await test('manual disconnect cancels pending reconnect and prevents resurrection', async () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].remoteClose();
    h.session.disconnectAll();
    await h.runTimeout(0);
    assert.equal(h.sockets.length, 1);
    assert.equal(h.session.status.control, 'offline');
    assert.equal(h.session.device, null);
  });

  await test('policy rejection stops reconnecting until the caller retries pairing', () => {
    const h = createHarness(Rock5aDeviceSession);
    let rejection = null;
    h.session.on('authorizationRequired', (event) => { rejection = event; });
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].remoteClose('invalid_token', 1008);
    assert.equal(h.session.status.control, 'offline');
    assert.equal(h.session.status.error.control, 'invalid_token');
    assert.equal(h.session.status.pairingRequired, true);
    assert.equal(h.timeouts.length, 0);
    assert.equal(rejection.channel, 'control');
    assert.equal(h.session.reconnectNow('control'), true);
    assert.equal(h.sockets.length, 2);
    h.session.disconnectAll();
  });

  await test('parses terminal status and preserves unknown fields', () => {
    const h = createHarness(Rock5aDeviceSession);
    let eventPayload = null;
    const statusFrames = [];
    h.session.on('terminalStatus', (payload) => { eventPayload = payload; });
    h.session.on('status', (status) => {
      if (status.terminalStatus) statusFrames.push(status.terminalStatus.fps);
    });
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({
      type: 'data',
      topic: 'device/rock5a/status',
      payload: { camera: 'ok', fps: 27, dropped_frames: 0, future_field: { value: 1 } },
    }));
    assert.deepEqual(eventPayload.future_field, { value: 1 });
    eventPayload.future_field.value = 99;
    assert.equal(h.session.status.terminalStatus.fps, 27);
    assert.equal(h.session.status.terminalStatus.dropped_frames, 0);
    assert.equal(h.session.status.terminalStatus.future_field.value, 1);
    assert.equal(h.session.status.freshness.terminalStatus.fresh, true);
    h.sockets[0].receive(JSON.stringify({
      type: 'data',
      topic: 'device/rock5a/status',
      payload: { camera: 'ok', fps: 28 },
    }));
    assert.deepEqual(statusFrames.slice(-2), [27, 28]);
    h.session.disconnectAll();
  });

  await test('accepts legacy raw gesture and terminal status messages', () => {
    const h = createHarness(Rock5aDeviceSession);
    const gestures = [];
    const statuses = [];
    h.session.on('gesture', (payload) => gestures.push(payload));
    h.session.on('terminalStatus', (payload) => statuses.push(payload));
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({ gesture: 'pinch', x: 0.2, y: 0.3 }));
    h.sockets[0].receive(JSON.stringify({
      type: 'terminal_status',
      data: { camera: 'ok', fps: 25 },
    }));
    assert.equal(gestures[0].gesture, 'pinch');
    assert.equal(statuses[0].fps, 25);
    assert.equal(h.session.status.freshness.gesture.fresh, true);
    assert.equal(h.session.status.freshness.terminalStatus.fresh, true);
    h.session.disconnectAll();
  });

  await test('unsubscribe prevents later callbacks', () => {
    const h = createHarness(Rock5aDeviceSession);
    let calls = 0;
    const unsubscribe = h.session.subscribe('gesture', () => { calls += 1; });
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    unsubscribe();
    h.sockets[0].receive(JSON.stringify({ gesture: 'pinch' }));
    assert.equal(calls, 0);
    h.session.disconnectAll();
  });

  await test('uses the server-compatible ping and recognises pong', () => {
    assert.deepEqual(JSON.parse(createRock5aPingMessage(123)), { type: 'ping', timestamp: 123 });
    assert.equal(isRock5aPongMessage('{"type":"pong","timestamp":124}'), true);
    const h = createHarness(Rock5aDeviceSession);
    let pongCount = 0;
    h.session.on('pong', () => { pongCount += 1; });
    h.session.acquire({ ip: '10.0.0.2' }, 'control');
    h.sockets[0].open();
    assert.equal(JSON.parse(h.sockets[0].sent[0]).type, 'ping');
    h.sockets[0].receive('{"type":"pong","timestamp":1000}');
    assert.equal(pongCount, 1);
    assert.equal(h.session.status.freshness.control.fresh, true);
    h.session.disconnectAll();
  });

  await test('waitForChannel resolves after the first fresh audio frame', async () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'voice');
    h.session.requestAudio('listen');
    const waiting = h.session.waitForChannel('audio', { fresh: true, timeoutMs: 5000 });
    h.sockets[1].open();
    h.sockets[1].receive(new ArrayBuffer(8));
    const result = await waiting;
    assert.equal(result.ok, true);
    assert.equal(result.status.freshness.audio.fresh, true);
    h.session.disconnectAll();
  });

  await test('health monitor reuses the shared control socket and releases only itself', () => {
    const h = createHarness(Rock5aDeviceSession);
    h.session.acquire({ ip: '10.0.0.2' }, 'gesture');
    const monitor = new ConnectionHealthMonitor({ session: h.session });
    const states = [];
    monitor.on('stateChange', (event) => states.push(event.to));
    monitor.connect('ws://10.0.0.2:8770');
    assert.equal(h.sockets.length, 1);
    h.sockets[0].open();
    assert.equal(monitor.isConnected(), true);
    assert.equal(states.includes('connected'), true);
    monitor.disconnect();
    assert.notEqual(h.sockets[0].readyState, FakeWebSocket.CLOSED);
    h.session.release('gesture');
    assert.equal(h.sockets[0].readyState, FakeWebSocket.CLOSED);
  });

  await test('health monitor URL parsing preserves security, path, and token', () => {
    assert.deepEqual(
      deviceFromTarget('wss://[2001:db8::5]:9443/control?token=abc'),
      {
        ip: '2001:db8::5',
        port: 9443,
        secure: true,
        control_path: '/control',
        token: 'abc',
      }
    );
  });

  console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`);
  if (failed > 0) process.exitCode = 1;
}

runTests().catch((error) => {
  console.error('Test runner error:', error);
  process.exitCode = 1;
});
