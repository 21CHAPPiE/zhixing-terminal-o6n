// Stage 3: a timed-out confirmation must never leave the terminal stuck.
// The Runtime pushes task.error CONFIRMATION_EXPIRED after 30 s; the terminal leaves the
// confirmation card, stops "thinking" and says so. An unrelated utterance that the Runtime
// refuses while a confirmation is still pending must not hide that pending confirmation.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { AssistantClient } from '../../../packages/web-sdk/src/index.js'

const load = async path => import(`data:text/javascript;base64,${Buffer.from(await readFile(new URL(path, import.meta.url), 'utf8')).toString('base64')}`)
const { TerminalInteraction, localTerminalContext } = await load('../src/services/terminalInteraction.js')
const runtime = { enabled: true, started: true, protocol_adapter: true, mock: false, undo_result_ack: true }

class Socket {
  static OPEN = 1
  constructor(url) { this.url = url; this.readyState = 1; this.messages = []; queueMicrotask(() => this.onopen?.()) }
  send(raw) { this.messages.push(JSON.parse(raw)) }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
  close() { this.readyState = 3 }
}

async function readyTerminal(t) {
  const saved = globalThis.WebSocket
  globalThis.WebSocket = Socket
  const assistant = new AssistantClient('confirmation-timeout-test')
  const feedback = [], spoken = []
  const controller = new TerminalInteraction({
    session: { subscribe: () => () => {} },
    gesture: { onGesture: () => () => {}, cursorClass: {}, disconnect() {} },
    voice: { queuedTTS: true, stopListening() {}, stopSpeaking() {}, async speak(text) { spoken.push(text); return true }, disconnect() {} },
    assistant,
    connectAssistant: async context => { await assistant.connect({ url: context.assistantWsUrl, reconnect: { enabled: false } }); return true },
    disconnectAssistant: () => assistant.disconnect(),
    connectMedia: () => {},
    context: localTerminalContext({ protocol: 'http:', host: 'board:8080', hostname: 'board', port: '8080' }),
    onFeedback: item => feedback.push(item), now: () => 0, setIntervalFn: () => 1, clearIntervalFn() {},
  })
  t.after(() => { controller.stop(); globalThis.WebSocket = saved })
  await controller.start()
  assistant._ws.receive({ type: 'connected', sessionId: 's1', runtime })
  assistant._ws.receive({ type: 'heartbeat.ack', payload: {} })
  assistant._ws.receive({ type: 'confirmation.request', requestId: 'confirm-1',
    payload: { taskId: 'task-1', actionName: 'flood.runAnalysis', humanReadableSummary: '分析古贤水库未来6小时淹没风险', expiresAt: 30000 } })
  assert.equal(controller.state.confirmation.taskId, 'task-1')
  return { controller, assistant, feedback, spoken }
}

const error = (requestId, taskId, errorCode, errorMessage) => ({ type: 'task.error', requestId,
  payload: { taskId, errorCode, errorMessage, recoverable: true } })

test('pushed confirmation timeout clears the card, ends the pending state and is announced', async t => {
  const h = await readyTerminal(t)
  h.spoken.length = 0
  h.assistant._ws.receive(error('error-1', 'task-1', 'CONFIRMATION_EXPIRED', '确认已超时（30秒内未确认），本次操作已取消、没有执行，请重新说出要做的事'))
  assert.equal(h.controller.state.confirmation, null)
  assert.match(h.controller.state.error, /确认已超时/)
  const last = h.feedback.at(-1)
  assert.equal(last.pending, false)
  assert.equal(last.error, true)
  await Promise.resolve()
  assert.deepEqual(h.spoken, ['确认已超时，已取消'])
  // The terminal stays usable: the next utterance is submitted normally.
  assert.equal(h.controller.submit('定位古贤水库'), true)
})

test('a refused unrelated utterance keeps the still-pending confirmation on screen', async t => {
  const h = await readyTerminal(t)
  h.assistant._ws.receive(error('error-2', 'task-1', 'TASK_STATE_INVALID', '当前任务尚未结束，请先取消或纠正当前任务'))
  assert.equal(h.controller.state.confirmation?.taskId, 'task-1')
  assert.match(h.controller.state.error, /尚未结束/)
  // Any other error still clears it.
  h.assistant._ws.receive(error('error-3', 'task-1', 'ACTION_FAILED', '执行失败'))
  assert.equal(h.controller.state.confirmation, null)
})
