/**
 * Tests for the legacy Rock5aConnection adapter.
 * Run: node guxian_vue/tests/test_lan_discovery.mjs
 */

import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

async function loadModules() {
  const sessionSource = await fs.readFile(
    path.join(__dirname, '..', 'src', 'services', 'rock5aDeviceSession.js'),
    'utf8'
  );
  const sessionUrl = `data:text/javascript;base64,${Buffer.from(sessionSource).toString('base64')}`;
  const discoverySource = await fs.readFile(
    path.join(__dirname, '..', 'src', 'utils', 'lan_discovery.js'),
    'utf8'
  );
  const linkedSource = discoverySource.replace(
    /import \{ getRock5aDeviceSession \} from ['"]\.\.\/services\/rock5aDeviceSession\.js['"]/,
    `import { getRock5aDeviceSession } from ${JSON.stringify(sessionUrl)}`
  );
  const discoveryUrl = `data:text/javascript;base64,${Buffer.from(linkedSource).toString('base64')}`;
  return {
    session: await import(sessionUrl),
    discovery: await import(discoveryUrl),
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

async function runTests() {
  globalThis.WebSocket = FakeWebSocket;
  const { session: sessionModule, discovery } = await loadModules();
  const { Rock5aDeviceSession } = sessionModule;
  const { Rock5aConnection } = discovery;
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

  function harness() {
    const sockets = [];
    const session = new Rock5aDeviceSession({
      webSocketFactory: (url) => {
        const socket = new FakeWebSocket(url);
        sockets.push(socket);
        return socket;
      },
      reconnectBaseDelayMs: 60000,
    });
    return { session, sockets };
  }

  console.log('\nRock5aConnection shared-session adapter:');

  await test('initializes offline without opening a socket', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    assert.equal(connection.connected, false);
    assert.equal(connection.device, null);
    assert.equal(connection._gestureWs, null);
    assert.equal(connection._audioWs, null);
    assert.equal(h.sockets.length, 0);
  });

  await test('two adapters share exactly one 8770 control socket', () => {
    const h = harness();
    const gesture = new Rock5aConnection({ session: h.session });
    const voice = new Rock5aConnection({ session: h.session });
    gesture.connect({ ip: '10.0.0.2' });
    voice.connect({ ip: '10.0.0.2' });
    assert.equal(h.sockets.length, 1);
    assert.equal(h.sockets[0].url, 'ws://10.0.0.2:8770');
    gesture.disconnect();
    assert.notEqual(h.sockets[0].readyState, FakeWebSocket.CLOSED);
    voice.disconnect();
    assert.equal(h.sockets[0].readyState, FakeWebSocket.CLOSED);
  });

  await test('opens 8771 only after audio is requested', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    connection.connect({ ip: '10.0.0.2' });
    assert.equal(h.sockets.length, 1);
    assert.equal(connection.requestAudio(), true);
    assert.equal(h.sockets.length, 2);
    assert.equal(h.sockets[1].url, 'ws://10.0.0.2:8771');
    connection.releaseAudio();
    assert.equal(h.sockets[1].readyState, FakeWebSocket.CLOSED);
    assert.equal(connection.status.audio, 'idle');
    connection.disconnect();
  });

  await test('registering an audio callback before connect requests audio on connect', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    connection.onAudioChunk(() => {});
    connection.connect({ ip: '10.0.0.2' });
    assert.equal(h.sockets.length, 2);
    connection.disconnect();
  });

  await test('connected means control online even while audio reconnects', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    let connectedCalls = 0;
    let disconnectedCalls = 0;
    connection.onAudioChunk(() => {});
    connection.onConnected(() => { connectedCalls += 1; });
    connection.onDisconnected(() => { disconnectedCalls += 1; });
    connection.connect({ ip: '10.0.0.2' });
    h.sockets[0].open();
    h.sockets[1].open();
    assert.equal(connection.connected, true);
    assert.equal(connectedCalls, 1);
    h.sockets[1].remoteClose('audio lost');
    assert.equal(connection.connected, true);
    assert.equal(connection.audioConnected, false);
    assert.equal(disconnectedCalls, 0);
    connection.disconnect();
    assert.equal(disconnectedCalls, 1);
  });

  await test('forwards v2 and legacy gesture payloads', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    const gestures = [];
    connection.onGesture((payload) => gestures.push(payload));
    connection.connect({ ip: '10.0.0.2' });
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({
      type: 'data',
      topic: 'device/rock5a/gesture',
      payload: { gesture: 'pinch' },
    }));
    h.sockets[0].receive(JSON.stringify({ gesture: 'open_palm' }));
    assert.deepEqual(gestures.map((item) => item.gesture), ['pinch', 'open_palm']);
    connection.disconnect();
  });

  await test('forwards real terminal status and exposes shared status', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    let terminalStatus = null;
    connection.onTerminalStatus((status) => { terminalStatus = status; });
    connection.connect({ ip: '10.0.0.2' });
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({
      type: 'data',
      topic: 'device/rock5a/status',
      payload: { camera: 'ok', fps: 28 },
    }));
    assert.equal(terminalStatus.fps, 28);
    assert.equal(connection.status.terminalStatus.camera, 'ok');
    assert.equal(connection.status.freshness.terminalStatus.fresh, true);
    connection.disconnect();
  });

  await test('disconnect removes subscriptions and prevents callback leaks', () => {
    const h = harness();
    const first = new Rock5aConnection({ session: h.session });
    const second = new Rock5aConnection({ session: h.session });
    let firstCalls = 0;
    let secondCalls = 0;
    first.onGesture(() => { firstCalls += 1; });
    second.onGesture(() => { secondCalls += 1; });
    first.connect({ ip: '10.0.0.2' });
    second.connect({ ip: '10.0.0.2' });
    first.disconnect();
    h.sockets[0].open();
    h.sockets[0].receive(JSON.stringify({ gesture: 'pinch' }));
    assert.equal(firstCalls, 0);
    assert.equal(secondCalls, 1);
    second.disconnect();
  });

  await test('forwards pairing rejection without starting a reconnect loop', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    let rejection = null;
    connection.onAuthorizationRequired((event) => { rejection = event; });
    connection.connect({ ip: '10.0.0.2' });
    h.sockets[0].remoteClose('invalid_token', 1008);
    assert.equal(rejection.reason, 'invalid_token');
    assert.equal(connection.status.pairingRequired, true);
    assert.equal(connection.status.control, 'offline');
    connection.disconnect();
  });

  await test('reconnecting to the same device is idempotent', () => {
    const h = harness();
    const connection = new Rock5aConnection({ session: h.session });
    const device = { ip: '10.0.0.2', port: 8770 };
    connection.connect(device);
    connection.connect(device);
    assert.equal(h.sockets.length, 1);
    connection.disconnect();
  });

  await test('exports discovery helpers', () => {
    assert.equal(typeof discovery.discoverDevices, 'function');
    assert.equal(typeof discovery.isHelperRunning, 'function');
    assert.equal(typeof discovery.resolveDiscoveryPort, 'function');
    assert.equal(typeof discovery.resetDiscoveryPortForTests, 'function');
  });

  await test('re-probes helper ports when the cached helper disappears', async () => {
    const originalFetch = globalThis.fetch;
    const requests = [];
    let firstPortHealthy = true;
    globalThis.fetch = async (url) => {
      requests.push(url);
      if (url.includes(':9882/health') && firstPortHealthy) {
        firstPortHealthy = false;
        return { ok: true, status: 200 };
      }
      if (url.includes(':8772/health')) return { ok: true, status: 200 };
      throw new Error('connection refused');
    };
    try {
      discovery.resetDiscoveryPortForTests();
      assert.equal(await discovery.resolveDiscoveryPort(), 9882);
      assert.equal(await discovery.isHelperRunning(), true);
      assert.equal(requests.some((url) => url.includes(':8772/health')), true);
    } finally {
      discovery.resetDiscoveryPortForTests();
      if (originalFetch) globalThis.fetch = originalFetch;
      else delete globalThis.fetch;
    }
  });

  console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`);
  if (failed > 0) process.exitCode = 1;
}

runTests().catch((error) => {
  console.error('Test runner error:', error);
  process.exitCode = 1;
});
