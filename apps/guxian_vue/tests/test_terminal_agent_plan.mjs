// Terminal page view of the Runtime's agentic features: the plan steps and their status, the
// one-time spoken plan description, intermediate steps not ending the turn, and standby reset.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { AssistantClient } from '../../../packages/web-sdk/src/index.js'

const load = async path => import(`data:text/javascript;base64,${Buffer.from(await readFile(new URL(path, import.meta.url), 'utf8')).toString('base64')}`)
const { TerminalInteraction, localTerminalContext } = await load('../src/services/terminalInteraction.js')
const runtime = { enabled: true, started: true, protocol_adapter: true, mock: false }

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
  const assistant = new AssistantClient('terminal-plan-test')
  let action
  const spoken = []
  const controller = new TerminalInteraction({
    session: { subscribe: () => () => {} },
    gesture: { onGesture: () => () => {}, onAction: fn => { action = fn; return () => { action = null } },
      cursorClass: {}, disconnect() {} },
    voice: { stopListening() {}, async speak(text) { spoken.push(text); return true }, disconnect() {} },
    assistant,
    connectAssistant: async context => { await assistant.connect({ url: context.assistantWsUrl, reconnect: { enabled: false } }); return true },
    disconnectAssistant: () => assistant.disconnect(),
    connectMedia: () => {},
    context: localTerminalContext({ protocol: 'http:', host: 'example.test:8080', hostname: 'example.test', port: '8080' }),
    setIntervalFn: () => 1, clearIntervalFn() {},
  })
  t.after(() => { controller.stop(); globalThis.WebSocket = saved })
  return { controller, assistant, spoken, gesture: name => action?.(name) }
}

async function ready(t) {
  const h = harness(t)
  await h.controller.start()
  h.assistant._ws.receive({ type: 'connected', sessionId: 's', runtime })
  h.assistant._ws.receive({ type: 'heartbeat.ack', payload: {} })
  return h
}

const plan = (state, statuses) => ({
  planId: 'plan-1', state, summary: '先选中薛峰水库，再打开面板', thought: '两件事按顺序做。',
  speech: '共2步：选中薛峰水库，再打开淹没分析面板。',
  steps: statuses.map((status, i) => ({ index: i + 1, label: ['选中薛峰水库', '打开淹没分析面板'][i], status, statusLabel: status })),
})
const status = (state, p, extra = {}) => ({ type: 'task.status', requestId: `r-${Math.random()}`,
  payload: { taskId: 't', state, actionName: 'cesium.selectObject', summary: `s-${state}`, plan: p, ...extra } })

test('plan is shown, announced once, and intermediate completion does not end the turn', async t => {
  const h = await ready(t)
  h.controller.submit('选中薛峰水库，再打开面板')
  h.assistant._ws.receive(status('EXECUTING', plan('running', ['running', 'planned']), { output: { thought: '两件事按顺序做。' } }))
  assert.deepEqual(h.controller.state.plan.steps.map(s => s.status), ['running', 'planned'])
  assert.equal(h.controller.state.thought, '两件事按顺序做。')
  assert.deepEqual(h.spoken, ['共2步：选中薛峰水库，再打开淹没分析面板。'])

  h.assistant._ws.receive(status('COMPLETED', plan('running', ['done', 'running'])))
  assert.equal(h.controller.state.awaitingReply, true)            // step 1 of 2: still working
  assert.equal(h.controller.state.thought, '两件事按顺序做。')    // kept while the plan runs
  assert.deepEqual(h.spoken, ['共2步：选中薛峰水库，再打开淹没分析面板。'])

  h.assistant._ws.receive(status('COMPLETED', plan('done', ['done', 'done'])))
  assert.equal(h.controller.state.awaitingReply, false)
  assert.equal(h.spoken.at(-1), 's-COMPLETED')                     // final result is spoken
})

test('a stopped plan keeps its step states on the error', async t => {
  const h = await ready(t)
  h.assistant._ws.receive({ type: 'task.error', requestId: 'e1', payload: {
    taskId: 't', errorCode: 'ACTION_FAILED', errorMessage: '计划第2/2步失败', plan: plan('stopped', ['done', 'failed']) } })
  assert.equal(h.controller.state.error, '计划第2/2步失败')
  assert.deepEqual(h.controller.state.plan.steps.map(s => s.status), ['done', 'failed'])
})

test('single requests behave as before (no plan, completion ends the turn)', async t => {
  const h = await ready(t)
  h.assistant._ws.receive(status('COMPLETED', undefined))
  assert.equal(h.controller.state.plan, null)
  assert.equal(h.controller.state.awaitingReply, false)
  assert.deepEqual(h.spoken, ['s-COMPLETED'])
})

test('two-fist exit (standby) asks the Runtime to forget the conversation', async t => {
  const h = await ready(t)
  h.gesture('exit_system')
  const reset = h.assistant._ws.messages.filter(m => m.type === 'context.update' && m.payload.conversationReset)
  assert.equal(reset.length, 1)
})

test('terminal page labels the summary as the thinking process and lists plan steps', async () => {
  const source = await readFile(new URL('../src/TerminalApp.vue', import.meta.url), 'utf8')
  assert.ok(source.includes('思考过程：{{ interaction.thought }}'))
  assert.ok(source.includes('v-for="step in interaction.plan.steps"'))
})
