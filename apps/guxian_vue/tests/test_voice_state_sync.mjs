// Stage 4: the business dashboard's floating orb mirrors the voice-owner terminal's state.
// Display only: the terminal keeps owning voice; nothing here starts or stops audio.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { AssistantClient } from '../../../packages/web-sdk/src/index.js'

const src = path => readFile(new URL(path, import.meta.url), 'utf8')
const load = async path => import(`data:text/javascript;base64,${Buffer.from(await src(path)).toString('base64')}`)
const sync = await load('../src/services/voiceStateSync.js')
const { TerminalInteraction, localTerminalContext } = await load('../src/services/terminalInteraction.js')

test('state priority: speaking > confirming > thinking > listening > idle', () => {
  const d = sync.deriveVoiceState
  assert.equal(d({}), 'idle')
  assert.equal(d({ listening: true }), 'listening')
  assert.equal(d({ listening: true, thinking: true }), 'thinking')
  assert.equal(d({ listening: true, thinking: true, confirming: true }), 'confirming')
  assert.equal(d({ listening: true, thinking: true, confirming: true, speaking: true }), 'speaking')
})

test('reporter sends on change, refreshes every 5 s, retries failed sends, and only for the voice owner', () => {
  let now = 0, owner = true, open = true
  const sources = { listening: false }
  const sent = []
  const reporter = new sync.VoiceStateReporter({
    read: () => sources, enabled: () => owner, now: () => now,
    send: message => { if (!open) return false; sent.push(message); return true },
    setIntervalFn: () => 1, clearIntervalFn() {},
  })
  reporter.start()
  assert.deepEqual(sent.map(m => m.state), ['idle'])
  assert.equal(sent[0].type, 'voice_state')
  now = 200; reporter.tick()
  assert.equal(sent.length, 1)                        // unchanged: no resend
  sources.listening = true; now = 400; reporter.tick()
  assert.deepEqual(sent.map(m => m.state), ['idle', 'listening'])
  now = 5400; reporter.tick()
  assert.deepEqual(sent.map(m => m.state), ['idle', 'listening', 'listening'])  // periodic refresh
  open = false; sources.listening = false; now = 5600; reporter.tick()
  assert.equal(sent.length, 3)
  open = true; now = 5800; reporter.tick()
  assert.equal(sent.at(-1).state, 'idle')             // retried once the socket is back
  owner = false; sources.speaking = true; now = 6000; reporter.tick()
  assert.equal(sent.at(-1).state, 'idle')             // non-owner pages never report
})

test('dashboard view maps the four states and falls back to idle when reports stop', () => {
  assert.deepEqual(sync.VOICE_STATE_VIEW.listening, { orbState: 'listening', label: '正在听…' })
  assert.deepEqual(sync.VOICE_STATE_VIEW.thinking, { orbState: 'thinking', label: '正在思考…' })
  assert.deepEqual(sync.VOICE_STATE_VIEW.speaking, { orbState: 'answering', label: '正在播报…' })
  assert.deepEqual(sync.VOICE_STATE_VIEW.confirming, { orbState: 'confirming', label: '等待确认' })
  let fire = null
  const changes = []
  const remote = new sync.RemoteVoiceState({ onChange: s => changes.push(s),
    setTimeoutFn: fn => { fire = fn; return 1 }, clearTimeoutFn() { fire = null } })
  remote.apply('thinking')
  remote.apply('not-a-state')
  remote.apply('speaking')
  assert.deepEqual(changes, ['thinking', 'idle', 'speaking'])
  fire()                                              // 15 s without a report
  assert.deepEqual(changes, ['thinking', 'idle', 'speaking', 'idle'])
})

class Socket {
  static OPEN = 1
  constructor(url) { this.url = url; this.readyState = 1; this.messages = []; queueMicrotask(() => this.onopen?.()) }
  send(raw) { this.messages.push(JSON.parse(raw)) }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
  close() { this.readyState = 3 }
}

test('terminal tracks "thinking" from submit until the Runtime answers', async t => {
  const saved = globalThis.WebSocket
  globalThis.WebSocket = Socket
  let now = 0, watchdog = null
  const assistant = new AssistantClient('voice-state-test')
  const controller = new TerminalInteraction({
    session: { subscribe: () => () => {} },
    gesture: { onGesture: () => () => {}, cursorClass: {}, disconnect() {} },
    voice: { stopListening() {}, stopSpeaking() {}, async speak() { return true }, disconnect() {} },
    assistant,
    connectAssistant: async context => { await assistant.connect({ url: context.assistantWsUrl, reconnect: { enabled: false } }); return true },
    disconnectAssistant: () => assistant.disconnect(),
    connectMedia: () => {},
    context: localTerminalContext({ protocol: 'http:', host: 'board:8080', hostname: 'board', port: '8080' }),
    onFeedback: () => {}, now: () => now, setIntervalFn: fn => { watchdog = fn; return 1 }, clearIntervalFn() {},
  })
  t.after(() => { controller.stop(); globalThis.WebSocket = saved })
  await controller.start()
  const ws = assistant._ws
  ws.receive({ type: 'connected', sessionId: 's1',
    runtime: { enabled: true, started: true, protocol_adapter: true, mock: false, undo_result_ack: true } })
  ws.receive({ type: 'heartbeat.ack', payload: {} })
  assert.equal(Boolean(controller.state.awaitingReply), false)

  controller.submit('古贤水库现在水位多少')
  assert.equal(controller.state.awaitingReply, true)
  ws.receive({ type: 'task.status', requestId: 'st-1', payload: { taskId: 't', state: 'EXECUTING', actionName: 'x' } })
  assert.equal(controller.state.awaitingReply, true)  // still working
  ws.receive({ type: 'task.status', requestId: 'st-2', payload: { taskId: 't', state: 'COMPLETED', summary: '水位 617 米' } })
  assert.equal(controller.state.awaitingReply, false)

  controller.submit('分析这里的淹没风险')
  ws.receive({ type: 'confirmation.request', requestId: 'c-1', payload: { taskId: 't2', humanReadableSummary: '分析' } })
  assert.equal(controller.state.awaitingReply, false)
  controller.submit('打开面板')
  ws.receive({ type: 'task.error', requestId: 'e-1', payload: { errorCode: 'X', errorMessage: '失败' } })
  assert.equal(controller.state.awaitingReply, false)

  controller.submit('没有回音的一句')
  now = 46000; ws.receive({ type: 'heartbeat.ack', payload: {} }); watchdog()
  assert.equal(controller.state.awaitingReply, false)  // never stuck "thinking"
})

test('terminal page reports and the dashboard orb displays (wiring)', async () => {
  const terminal = await src('../src/TerminalApp.vue')
  assert.match(terminal, /new VoiceStateReporter\(/)
  assert.match(terminal, /enabled: \(\) => this\.voice\.isVoiceOwner/)
  assert.match(terminal, /terminalSession\.sendControl\(JSON\.stringify\(message\)\)/)
  assert.match(terminal, /_voiceStateReporter\.stop\(\)/)
  const app = await src('../src/App.vue')
  assert.match(app, /subscribe\('data'/)
  assert.match(app, /VOICE_STATE_TOPIC/)
  assert.match(app, /applyRemoteVoiceState/)
  const orb = await src('../src/components/SmartOrb.vue')
  assert.match(orb, /applyRemoteVoiceState\(state\)/)
  assert.match(orb, /remoteVoiceLabel/)
  assert.match(orb, /confirming:/)
  // The dashboard orb stays visible; the terminal orb stays hidden.
  assert.doesNotMatch(app, /\.smart-orb-root\s*\{\s*display:\s*none/)
  assert.match(terminal, /#rock5a-terminal-app \.smart-orb-root \{ display: none !important; \}/)
})
