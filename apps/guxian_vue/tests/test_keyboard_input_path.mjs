// Touch-keyboard questions must take exactly the same path as recognised speech:
// keyboard "确认" -> TerminalApp.sendAssistantTranscript -> TerminalInteraction.submit ->
// speech.transcript (same envelope), so the Runtime applies the same control-word,
// fusion, whitelist, schema and confirmation checks. There is no separate text channel.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { AssistantClient } from '../../../packages/web-sdk/src/index.js'

const src = path => readFile(new URL(path, import.meta.url), 'utf8')
const load = async path => import(`data:text/javascript;base64,${Buffer.from(await src(path)).toString('base64')}`)
const { TerminalInteraction, localTerminalContext } = await load('../src/services/terminalInteraction.js')

test('keyboard submit is wired to the same handler as speech transcripts', async () => {
  const app = await src('../src/TerminalApp.vue')
  const shell = await src('../src/components/web-terminal/Rock5aTerminalShell.vue')
  const keyboard = await src('../src/components/web-terminal/WebVirtualKeyboard.vue')
  assert.match(app, /@keyboard-submit="sendAssistantTranscript"/)
  assert.match(app, /<SmartOrb[^>]*@speech-transcript="sendAssistantTranscript"/)
  assert.match(shell, /<WebVirtualKeyboard[^>]*@submit="\$emit\('keyboard-submit', \$event\)"/)
  // sendAssistantTranscript has a single implementation that only calls TerminalInteraction.submit.
  const handler = app.match(/sendAssistantTranscript\(text[^)]*\) \{([\s\S]*?)\n {4}\},/)[1]
  assert.match(handler, /this\._interaction\.submit\(text, language/)
  assert.doesNotMatch(handler, /assistant\.|_send|action\.invoke|reportTaskResult/)
  // The keyboard itself never talks to the assistant or invokes actions.
  assert.doesNotMatch(keyboard, /assistant|action\.invoke|_send\(/)
})

test('keyboard confirm emits the typed text once and closes', async () => {
  const keyboard = await src('../src/components/web-terminal/WebVirtualKeyboard.vue')
  const script = keyboard.match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(/^import .*$/m, '')
    .replace('export default', 'return')
  const component = new Function('editText', 'isEditableElement', 'KEYBOARD_LAYOUTS', 'keyValue', script)(
    () => ({}), () => true, { zh: [] }, key => key)
  const emitted = []
  const ctx = { ...component.data(), ...component.methods, $emit: (...args) => emitted.push(args),
    $refs: { pad: { value: '  古贤水库现在水位多少  ' } } }
  ctx.standalone = true
  ctx.visible = true
  component.methods.confirm.call(ctx)
  assert.deepEqual(emitted, [['submit', '古贤水库现在水位多少']])
  assert.equal(ctx.visible, false)
})

class Socket {
  static OPEN = 1
  constructor(url) { this.url = url; this.readyState = 1; this.messages = []; queueMicrotask(() => this.onopen?.()) }
  send(raw) { this.messages.push(JSON.parse(raw)) }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
  close() { this.readyState = 3 }
}

test('typed and spoken text produce identical speech.transcript envelopes', async t => {
  const saved = globalThis.WebSocket
  globalThis.WebSocket = Socket
  const assistant = new AssistantClient('keyboard-path-test')
  const controller = new TerminalInteraction({
    session: { subscribe: () => () => {} },
    gesture: { onGesture: () => () => {}, cursorClass: {}, disconnect() {} },
    voice: { stopListening() {}, async speak() { return true }, disconnect() {} },
    assistant,
    connectAssistant: async context => { await assistant.connect({ url: context.assistantWsUrl, reconnect: { enabled: false } }); return true },
    disconnectAssistant: () => assistant.disconnect(),
    connectMedia: () => {},
    context: localTerminalContext({ protocol: 'http:', host: 'board:8080', hostname: 'board', port: '8080' }),
    onFeedback: () => {}, now: () => 0, setIntervalFn: () => 1, clearIntervalFn() {},
  })
  t.after(() => { controller.stop(); globalThis.WebSocket = saved })
  await controller.start()
  assistant._ws.receive({ type: 'connected', sessionId: 's1',
    runtime: { enabled: true, started: true, protocol_adapter: true, mock: false, undo_result_ack: true } })
  assistant._ws.receive({ type: 'heartbeat.ack', payload: {} })

  const before = assistant._ws.messages.length
  // Voice: SmartOrb final transcript (with recognition metadata). Keyboard: plain text.
  assert.equal(controller.submit('定位古贤水库', 'zh', { requestId: 'speech-voice-1' }), true)
  assert.equal(controller.submit('定位古贤水库', 'zh'), true)
  const [voice, typed] = assistant._ws.messages.filter(m => m.type === 'speech.transcript')
  assert.ok(voice && typed)
  assert.equal(typed.type, voice.type)
  assert.deepEqual(Object.keys(typed.payload).sort(), Object.keys(voice.payload).sort())
  assert.deepEqual({ ...typed.payload }, { ...voice.payload })
  assert.deepEqual(Object.keys(typed).sort(), Object.keys(voice).sort())
  // Submitting text produces only speech.transcript messages (no action/confirm side channel).
  assert.deepEqual(assistant._ws.messages.slice(before).map(m => m.type), ['speech.transcript', 'speech.transcript'])
})
