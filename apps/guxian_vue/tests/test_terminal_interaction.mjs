import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { AssistantClient } from '../../../packages/web-sdk/src/index.js'

const load = async path => import(`data:text/javascript;base64,${Buffer.from(await readFile(new URL(path, import.meta.url), 'utf8')).toString('base64')}`)
const { TerminalInteraction, localTerminalContext } = await load('../src/services/terminalInteraction.js')
const { connectionContextToDevice } = await load('../src/services/rock5aConnectionContext.js')
const { VoiceStateReporter } = await load('../src/services/voiceStateSync.js')
const runtime = { enabled: true, started: true, protocol_adapter: true, mock: false, undo_result_ack: true }

class Socket {
  static OPEN = 1
  constructor(url) { this.url = url; this.readyState = 1; this.messages = []; queueMicrotask(() => this.onopen?.()) }
  send(raw) { this.messages.push(JSON.parse(raw)) }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
  close() { this.readyState = 3 }
}

function harness(t) {
  const saved = globalThis.WebSocket
  globalThis.WebSocket = Socket
  const assistant = new AssistantClient('terminal-test')
  let status, gesture, watchdog, now = 0, mediaContext, stopped = 0
  const feedback = [], spoken = []
  const controller = new TerminalInteraction({
    session: { subscribe: (_name, fn) => { status = fn; return () => { status = null } } },
    gesture: { onGesture: fn => { gesture = fn; return () => { gesture = null } }, cursorClass: { controlEnabled: true }, disconnect() { stopped++ } },
    voice: { stopListening() { spoken.push('stop-listening') }, async speak(text) { spoken.push(text); return true }, disconnect() { stopped++ } },
    assistant,
    connectAssistant: async context => { await assistant.connect({ url: context.assistantWsUrl, reconnect: { enabled: false } }); return true },
    disconnectAssistant: () => assistant.disconnect(),
    connectMedia: context => { mediaContext = context },
    context: localTerminalContext({ protocol: 'https:', host: 'example.test:8443', hostname: 'example.test', port: '8443' }),
    onFeedback: item => feedback.push(item), now: () => now,
    setIntervalFn: fn => { watchdog = fn; return 1 }, clearIntervalFn() { watchdog = null },
  })
  t.after(() => { controller.stop(); globalThis.WebSocket = saved })
  return { controller, assistant, feedback, spoken,
    status: value => status?.(value), gesture: value => gesture?.(value),
    expire: () => { now += 16000; watchdog?.() },
    get mediaContext() { return mediaContext }, get stopped() { return stopped } }
}

function ready(h) {
  h.assistant._ws.receive({ type: 'connected', sessionId: 'session-1', runtime })
  h.assistant._ws.receive({ type: 'heartbeat.ack', payload: {} })
}

test('same-origin context retains proxy paths, TLS and port for both media channels', () => {
  const context = localTerminalContext({ protocol: 'https:', host: 'example.test:8443', hostname: 'example.test', port: '8443' })
  const device = connectionContextToDevice(context)
  assert.equal(context.assistantWsUrl, 'wss://example.test:8443/ws/control')
  assert.equal(device.control_path, '/ws/control')
  assert.equal(device.audio_path, '/ws/audio')
  assert.equal(device.port, 8443)
  assert.equal(device.secure, true)
})

test('transport open is not protocol ready; runtime ack gates one transcript envelope', async t => {
  const h = harness(t)
  await h.controller.start()
  assert.equal(h.controller.state.protocolReady, false)
  assert.equal(h.controller.submit('打开面板'), false)
  ready(h)
  assert.equal(h.controller.submit('打开面板'), true)
  const speech = h.assistant._ws.messages.filter(m => m.type === 'speech.transcript')
  assert.equal(speech.length, 1)
  assert.equal(speech[0].payload.text, '打开面板')
  assert.equal(speech[0].sessionId, 'session-1')
  assert.ok(speech[0].requestId && speech[0].timestamp && speech[0].clientId)
  assert.deepEqual(h.assistant.getRegisteredActions(), []) // remote business provider owns actions
  assert.equal(h.mediaContext.audioWsUrl, 'wss://example.test:8443/ws/audio')
})

test('mock runtime and missing adapter never become production protocol ready', async t => {
  const h = harness(t)
  await h.controller.start()
  for (const changed of [{ mock: true }, { protocol_adapter: false }, { started: false }]) {
    h.assistant._ws.receive({ type: 'connected', runtime: { ...runtime, ...changed } })
    h.assistant._ws.receive({ type: 'heartbeat.ack' })
    assert.equal(h.controller.state.protocolReady, false)
  }
})

test('control/audio status, gesture cursor, timeout and reconnect recover without replay', async t => {
  const h = harness(t)
  await h.controller.start()
  ready(h)
  h.status({ control: 'connected', audio: 'connected' })
  h.gesture({ x: 100, y: 200 })
  assert.equal(h.controller.state.audio, 'connected')
  assert.equal(h.controller.state.cursor.x, 100)
  h.controller.submit('一次输入')
  h.expire()
  assert.equal(h.controller.state.protocolReady, false)
  const oldSocket = h.assistant._ws
  // A timed-out connection may still appear open: explicit retry must replace it.
  await h.controller.connect()
  assert.notEqual(h.assistant._ws, oldSocket)
  ready(h)
  assert.equal(h.controller.state.protocolReady, true)
  assert.equal(h.assistant._ws.messages.filter(m => m.type === 'speech.transcript').length, 0)
  h.assistant._ws.onclose({ code: 1006, reason: 'test disconnect' })
  assert.equal(h.controller.state.protocolReady, false)
  await h.controller.connect()
  ready(h)
  assert.equal(h.controller.state.protocolReady, true)
})

test('confirmation, action failure, completion and undo reflect protocol feedback only', async t => {
  const h = harness(t)
  await h.controller.start()
  ready(h)
  const ws = h.assistant._ws
  ws.receive({ type: 'confirmation.request', requestId: 'confirm-1', payload: { taskId: 't1', humanReadableSummary: '确认操作' } })
  assert.equal(h.controller.confirm(true), true)
  assert.ok(ws.messages.some(m => m.type === 'confirmation.response' && m.payload.taskId === 't1' && m.payload.accepted))
  ws.receive({ type: 'task.error', payload: { errorCode: 'ACTION_NOT_FOUND', errorMessage: '业务执行端未连接' } })
  assert.equal(h.controller.state.error, '业务执行端未连接')
  assert.equal(h.controller.undo(), false)
  const completed = { type: 'task.status', requestId: 'done-1', payload: { taskId: 't1', actionName: 'ui.openPanel', state: 'COMPLETED', summary: '执行端已完成' } }
  ws.receive(completed)
  ws.receive(completed)
  assert.deepEqual(h.spoken, ['stop-listening', '执行端已完成'])
  assert.equal(h.controller.undo(), true)
  assert.ok(ws.messages.some(m => m.type === 'task.undo' && m.payload.taskId === 't1'))
  ws.receive({ type: 'task.undo.ack', payload: { taskId: 't1' } })
  assert.equal(h.controller.state.task.state, 'UNDONE')
  assert.equal(h.controller.undo(), false)
})

test('real SDK executes a supplied test provider and reports invoke/result/undo fields', async t => {
  const h = harness(t)
  await h.controller.start()
  const provider = new AssistantClient('test-only-business-provider')
  t.after(() => provider.disconnect())
  let value = 'before'
  provider.registerAction({ name: 'ui.openPanel', inputSchema: { type: 'object', required: ['panelId'] },
    riskLevel: 'read', execute: async args => { value = args.panelId; return { success: true, output: { opened: true }, undoToken: 'restore-1' } },
    undo: async () => { value = 'before' } })
  await provider.connect({ url: 'ws://test-only/provider', reconnect: { enabled: false } })
  provider._ws.receive({ type: 'action.invoke', requestId: 'invoke-1', payload: {
    taskId: 't1', rootTaskId: 'root-1', revision: 1, actionName: 'ui.openPanel', arguments: { panelId: 'flood-analysis' } } })
  await new Promise(resolve => setImmediate(resolve))
  const result = provider._ws.messages.find(m => m.type === 'action.result')
  assert.equal(value, 'flood-analysis')
  assert.equal(result.correlationId, 'invoke-1')
  assert.equal(result.payload.rootTaskId, 'root-1')
  assert.equal(result.payload.success, true)
  provider._ws.receive({ type: 'action.invoke', requestId: 'undo-invoke-1', payload: { taskId: 't1', actionName: 'undo.ui.openPanel', undoToken: 'restore-1' } })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(value, 'before')
  const undoResult = provider._ws.messages.find(m => m.type === 'action.result' && m.payload.actionName === 'undo.ui.openPanel')
  assert.equal(undoResult.correlationId, 'undo-invoke-1')
  assert.equal(undoResult.payload.success, true)
})

test('stop releases subscriptions and media owners; no later input is submitted', async t => {
  const h = harness(t)
  await h.controller.start()
  ready(h)
  h.controller.stop()
  assert.equal(h.stopped, 2)
  assert.equal(h.controller.submit('不可发送'), false)
})


test('SDK handshake timeout and close-before-open reject instead of hanging', async t => {
  const h = harness(t)
  // Do not queue the superclass open callback for this transport.
  class PendingSocket {
    static OPEN = 1
    constructor() { this.readyState = 0 }
    close() { this.readyState = 3 }
  }
  globalThis.WebSocket = PendingSocket
  const client = new AssistantClient('timeout-test')
  t.after(() => client.disconnect())
  await assert.rejects(client.connect({ url: 'ws://test', connectTimeoutMs: 5, reconnect: { enabled: false } }), /timed out/)
  const attempt = client.connect({ url: 'ws://test', reconnect: { enabled: false } })
  client._ws.onclose({ code: 1006, reason: 'closed' })
  await assert.rejects(attempt, /closed before/)
})

test('new undo acknowledgement is feedback only, legacy acknowledgement stays compatible', async t => {
  const h = harness(t)
  await h.controller.start()
  let restores = 0
  h.assistant.registerAction({ name: 'ui.openPanel', execute: async () => ({ success: true }), undo: async () => { restores++ } })
  ready(h)
  h.assistant._ws.receive({ type: 'task.undo.ack', payload: { taskId: 't1', actionName: 'ui.openPanel' } })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(restores, 0)
  h.assistant._ws.receive({ type: 'connected', sessionId: 'legacy', runtime: {} })
  h.assistant._ws.receive({ type: 'task.undo.ack', payload: { taskId: 't1', actionName: 'ui.openPanel' } })
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(restores, 1)
})

test('actual TerminalApp provides shared services, mounts controller and wires transcript/undo', async () => {
  const source = await readFile(new URL('../src/TerminalApp.vue', import.meta.url), 'utf8')
  const script = source.match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .+ from .+$/gm, '').replace('export default', 'return')
  let captured, sessionListener
  class Service { connect(context, device) { this.device = device } onStreamingEvent(fn) { this.streamingEvent = fn } }
  class Controller {
    constructor(options) { captured = options }
    start() { this.started = true }
    stop() { this.stopped = true }
    submit(...args) { this.submitted = args }
    confirm(value) { this.confirmed = value }
    undo() { this.undone = true }
  }
  const session = { subscribe: (_name, fn) => { sessionListener = fn; return () => {} } }
  const savedWindow = globalThis.window
  globalThis.window = { location: { protocol: 'http:', host: 'localhost:8080', hostname: 'localhost', port: '8080' } }
  try {
    const names = ['Rock5aTerminalShell', 'HydroPetCanvas', 'SmartOrb', 'VirtualCursor', 'VoiceService', 'GestureService',
      'getRock5aDeviceSession', 'getAssistantClient', 'connectAssistantClient', 'disconnectAssistantClient',
      'TerminalInteraction', 'localTerminalContext', 'connectionContextToDevice', 'fetchBuildInfo', 'VoiceStateReporter']
    const component = new Function(...names, script)({}, {}, {}, {}, Service, Service,
      () => session, () => ({}), () => {}, () => {}, Controller, localTerminalContext, connectionContextToDevice, async () => ({}),
      VoiceStateReporter)
    const ctx = { ...component.data(), ...component.methods, $refs: { orb: { applyRuntimeFeedback() {} } } }
    assert.equal(component.provide.call(ctx).terminalSession, session)
    component.mounted.call(ctx)
    assert.equal(ctx._interaction.started, true)
    ctx.voice.streamingEvent({ payload: { event: 'partial', text: '增量文字' } })
    assert.equal(ctx.streamingPartial, '增量文字')
    captured.connectMedia(captured.context)
    assert.equal(ctx.voice.device.audio_path, '/ws/audio')
    assert.equal(ctx.gesture.device.control_path, '/ws/control')
    ctx.sendAssistantTranscript('中文输入', 'zh')
    assert.deepEqual(ctx._interaction.submitted, ['中文输入', 'zh'])
    ctx.sendAssistantTranscript('最终输入', 'zh', { requestId: 'stream-final' })
    assert.deepEqual(ctx._interaction.submitted, ['最终输入', 'zh', { requestId: 'stream-final' }])
    ctx.undoTask()
    assert.equal(ctx._interaction.undone, true)
    sessionListener({ control: 'connected' })
    assert.equal(ctx.terminalStatus.control, 'connected')
    component.beforeDestroy.call(ctx)
    assert.equal(ctx._voiceStateReporter.timer, null)
    assert.equal(ctx._interaction.stopped, true)
    assert.ok(source.includes('@speech-transcript="sendAssistantTranscript"'))
    assert.ok(!source.includes("import App from"))
  } finally { globalThis.window = savedWindow }
})


test('terminal half duplex rejects microphone activation during TTS without touching devices', async () => {
  let source = await readFile(new URL('../src/services/voiceService.js', import.meta.url), 'utf8')
  source = source.replace(/^import .+$/gm, '')
  source = 'const getRock5aDeviceSession = () => ({});\n' + source
  const { VoiceService } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
  const voice = new VoiceService({ session: {}, halfDuplex: true })
  voice._isSpeaking = true
  assert.deepEqual(await voice.startListening(), { ok: false, reason: 'tts_playing' })
  assert.equal(voice._listeningStartPromise, null)
  assert.equal(new VoiceService({ session: {} })._halfDuplex, false)
})
