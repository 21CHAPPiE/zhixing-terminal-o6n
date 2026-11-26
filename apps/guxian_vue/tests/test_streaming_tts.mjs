import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { test } from 'node:test'
let source = await fs.readFile(new URL('../src/services/voiceService.js', import.meta.url), 'utf8')
source = source.replace(/^import .*\n/gm, '')
const { VoiceService, speechSummary } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
const controllerSource = await fs.readFile(new URL('../src/services/terminalInteraction.js', import.meta.url), 'utf8')
const { TerminalInteraction } = await import(`data:text/javascript;base64,${Buffer.from(controllerSource).toString('base64')}`)
function voice(t) {
  const saved = { fetch: globalThis.fetch, window: globalThis.window, asr: globalThis.StreamingAsrClient }
  t.after(() => { Object.assign(globalThis, { fetch: saved.fetch, window: saved.window, StreamingAsrClient: saved.asr }) })
  globalThis.window = { location: { protocol: 'http:', host: 'board:8080' } }
  const session = { releaseAudio() {}, getStatus() { return {} }, requestAudio() { return true }, async waitForChannel() { return { ok: true } } }
  const value = new VoiceService({ session, localSpeech: true, halfDuplex: true, voiceOwner: true }) // this suite tests the voice-owner page
  value.setQueuedTTS(true)
  return value
}

test('speech fallback is short, optional, and Unicode safe', () => {
  assert.equal(speechSummary('完整第一句。第二句。'), '完整第一句。')
  assert.equal(speechSummary('完整回答', { bad: true }), '完整回答')
  assert.equal(Array.from(speechSummary('长'.repeat(80))).length, 50)
  assert.equal(speechSummary('完整回答', '朗读版'), '朗读版')
})

test('board queue receives only speech; normal completion clears speaking state', async t => {
  const v = voice(t), requests = []
  globalThis.fetch = async (url, options = {}) => {
    requests.push([url, options])
    return { ok: true, json: async () => url === '/api/local-speech/playback' ? { request_id: 'job' } : { state: 'completed' } }
  }
  assert.equal(await v.speak('完整回答保留在界面。另有很多内容。', { speech: '简短播报。' }), true)
  assert.equal(JSON.parse(requests[0][1].body).input, '简短播报。')
  assert.equal(v.isSpeaking, false)
  assert.ok(requests.every(([url]) => !url.includes('8011')))
})

test('cancel HTTP arriving before an old start response cannot resume the old reply', async t => {
  const v = voice(t), controls = []
  let resolveStart
  globalThis.fetch = (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : null
    controls.push([url, body])
    if (url === '/api/local-speech/playback') return new Promise(resolve => { resolveStart = resolve })
    return Promise.resolve({ ok: true, json: async () => ({ cancelled: true }) })
  }
  const pending = v.speak('旧回答。')
  v.cancelSpeechTurn()
  resolveStart({ ok: true, json: async () => ({ request_id: 'old' }) })
  assert.equal(await pending, false)
  assert.ok(controls[1][1].sequence > controls[0][1].sequence)
  assert.equal(controls.length, 2)
  assert.equal(v.isSpeaking, false)
  assert.equal(await v.speak('退出后迟到的回答。'), true)
  assert.equal(controls.length, 2, 'suppressed turn must not enqueue another reply')
})

test('barge-in forwards final cancel only and discards ordinary TTS echo', async t => {
  const v = voice(t), submitted = [], controls = []
  globalThis.fetch = async (url, options) => { controls.push(url); return { ok: true, json: async () => ({}) } }
  let callbacks
  globalThis.StreamingAsrClient = class {
    constructor(options) { callbacks = options }
    cancel() {}
  }
  v.onSubmit(text => submitted.push(text))
  v._streamingEnabled = true; v._bargeOnly = true; v._isListening = true; v._isSpeaking = true
  v._newStreamingClient()
  const event = { requestId: 'final', sessionId: 's', payload: { utteranceId: 'u', sequence: 2 } }
  callbacks.onFinal('已取消', event)
  callbacks.onFinal('不要取消', event)
  assert.deepEqual(submitted, [])
  callbacks.onFinal('取消', event)
  assert.deepEqual(submitted, ['取消'])
  assert.equal(v.isSpeaking, false)
  assert.ok(controls.includes('/api/local-speech/playback/cancel'))
})

test('failed status polling cancels physical playback and permits a later turn', async t => {
  const v = voice(t), controls = []
  globalThis.fetch = async (url, options = {}) => {
    controls.push(url)
    if (url === '/api/local-speech/playback') return { ok: true, json: async () => ({ request_id: 'j' }) }
    if (url.includes('/playback/j')) return { ok: false, status: 503 }
    return { ok: true, json: async () => ({ cancelled: true }) }
  }
  assert.equal(await v.speak('测试失败恢复。'), false)
  assert.equal(v.isSpeaking, false)
  assert.ok(controls.includes('/api/local-speech/playback/cancel'))
})

test('new user turn drops late chat speech while retaining full UI reply and thought', async () => {
  const sent = [], spoken = [], feedback = []
  const voice = { queuedTTS: true, beginSpeechTurn() {}, async speak(...args) { spoken.push(args); return true } }
  const controller = new TerminalInteraction({
    voice, assistant: { isConnected: true, reportSpeechTranscript(...args) { sent.push(args) } },
    onFeedback: event => feedback.push(event),
  })
  controller.active = true; controller.state.protocolReady = true
  controller.submit('旧问题'); const old = sent[0][3].requestId
  controller.submit('新问题'); const current = sent[1][3].requestId
  controller.receive({ type: 'task.status', correlationId: old, payload: { state: 'COMPLETED', actionName: '', summary: '迟到旧回答' } })
  assert.deepEqual(spoken, [])
  controller.receive({ type: 'task.status', correlationId: current, payload: { state: 'COMPLETED', actionName: '', summary: '完整界面回答。详细说明。', output: { speech: '简短朗读。', thought: '这是对新问题的理解。' } } })
  assert.equal(controller.state.task.summary, '完整界面回答。详细说明。')
  assert.equal(controller.state.thought, '这是对新问题的理解。')
  assert.deepEqual(spoken, [['完整界面回答。详细说明。', { speech: '简短朗读。' }]])
  assert.equal(feedback[0].text, '完整界面回答。详细说明。')
})

test('confirmation, undo and cancellation use the actual cached acknowledgement phrases', () => {
  const spoken = []
  const controller = new TerminalInteraction({ voice: { queuedTTS: true, async speak(text) { spoken.push(text) } }, onFeedback() {} })
  controller.active = true
  controller.receive({ type: 'confirmation.request', payload: { humanReadableSummary: '真实工具和参数仍在界面显示' } })
  controller.receive({ type: 'task.undo.ack', payload: { taskId: 'undo' } })
  controller.receive({ type: 'task.status', payload: { state: 'CANCELLED' } })
  assert.deepEqual(spoken, ['请确认是否执行', '已撤销', '已取消'])
})

test('real SmartOrb wave handler interrupts even during the answering guard', async () => {
  const vue = await fs.readFile(new URL('../src/components/SmartOrb.vue', import.meta.url), 'utf8')
  const body = vue.split('_setupGestureCallbacks() {')[1].split('      this.gestureService.onAction(this._gestureActionHandler)')[0]
  const setup = new Function('panelStore', body + 'this.gestureService.onAction(this._gestureActionHandler)')
  let handler, cancelled = 0, openedNew = 0
  const context = {
    terminalSession: { getStatus: () => ({ control: 'connected', freshness: { control: { fresh: true } } }) },
    gestureService: { onAction(fn) { handler = fn } },
    voiceService: { queuedTTS: true, isSpeaking: true, cancelSpeechTurn() { cancelled++ }, beginSpeechTurn() { openedNew++ } },
    isThinking: true, orbState: 'answering', panelOpen: true, isListening: false,
    $nextTick(fn) { fn() },
    _cancelListeningStart() {}, _returnToConnectedIdle() {}, toggleListening() {},
  }
  const panels = { close() {}, setLeftBoard() {}, setRightBoard() {} }
  setup.call(context, panels)
  handler('bye')
  assert.equal(cancelled, 1); assert.equal(context.panelOpen, false)
  handler('fist_hold')
  assert.equal(openedNew, 1)
})


test('business dashboard enables board speech and preserves final ASR metadata', async t => {
  const source = await fs.readFile(new URL('../src/App.vue', import.meta.url), 'utf8')
  const configure = source.match(/async _configureBoardSpeech\(\) \{([\s\S]*?)\n    \},\n    async _loadBuildInfo/)[1]
  const submit = source.match(/sendAssistantTranscript\(text, language = 'zh', transcriptMetadata = null\) \{([\s\S]*?)\n    \},\n    _startAssistantContextReporting/)[1]
  const saved = globalThis.fetch; t.after(() => { globalThis.fetch = saved })
  globalThis.fetch = async url => ({ ok: true, json: async () => url.includes('streaming-asr') ? { enabled: true } : { enabled: true, board_playback: true } })
  const configured = [], reports = []
  const context = { voice: { setStreamingSpeech: x => configured.push(['asr', x]), setLocalSpeech: x => configured.push(['local', x]), setQueuedTTS: x => configured.push(['queue', x]), beginSpeechTurn: () => configured.push(['new']) },
    assistant: { reportSpeechTranscript: (...args) => reports.push(args) }, _activeSpeechRequest: 'previous', _retiredSpeechRequests: new Set() }
  await new (Object.getPrototypeOf(async function() {}).constructor)(configure).call(context)
  assert.deepEqual(configured, [['asr', true], ['local', true], ['queue', true]])
  new Function('text', 'language', 'transcriptMetadata', submit).call(context, '新问题', 'zh', { requestId: 'final-1', utteranceId: 'u' })
  assert.ok(context._retiredSpeechRequests.has('previous'))
  assert.equal(reports[0][3].requestId, 'final-1')
  assert.equal(reports[0][3].utteranceId, 'u')
})

test('business development proxy rejects foreign origins and supports board ASR websocket', async () => {
  const { createRequire } = await import('node:module')
  const require = createRequire(import.meta.url)
  const config = require('../vue.config.js')
  const routes = config.devServer.proxy
  assert.equal(routes['/ws/asr'].ws, true)
  const writes = [], status = []
  const proxy = { setHeader: (...args) => writes.push(args), destroy: () => status.push('destroyed') }
  routes['/api/local-speech'].onProxyReq(proxy, { headers: { host: 'board:8081', origin: 'http://board:8081' } }, {})
  assert.deepEqual(writes, [['Origin', 'http://127.0.0.1:8080']])
  routes['/api/local-speech'].onProxyReq(proxy, { headers: { host: 'board:8081', origin: 'http://foreign' } }, { writeHead: n => status.push(n), end() {} })
  assert.deepEqual(status, [403, 'destroyed'])
  assert.equal(writes.length, 1)
})
