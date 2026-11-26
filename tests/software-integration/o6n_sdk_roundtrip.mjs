// Real loopback WS/SDK integration. The business action below only changes memory.
import assert from 'node:assert/strict'
import { AssistantClient } from '../../packages/web-sdk/src/index.js'

import fs from 'node:fs'
const speech = process.argv[3] ? JSON.parse(fs.readFileSync(process.argv[3], 'utf8')).text : '打开测试面板'
const url = process.argv[2]
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(new URL(url).hostname))
const terminal = new AssistantClient('o6n-test-terminal')
const provider = new AssistantClient('o6n-test-provider')
const messages = [], providerMessages = []
let value = 'before', executions = 0, restores = 0
terminal.onProtocolMessage(m => messages.push(m))
provider.onProtocolMessage(m => providerMessages.push(m))
provider.registerAction({
  name: 'ui.openPanel', description: 'TEST ONLY: mutate in-memory panel value',
  riskLevel: 'write', timeout: 2000,
  inputSchema: { type: 'object', required: ['panelId'], properties: { panelId: { type: 'string' } } },
  execute: async args => { executions++; value = args.panelId; return { success: true, summary: '测试面板已打开', undoToken: 'test-restore', output: { opened: true } } },
  undo: async () => { restores++; value = 'before' },
})
const options = { url, token: '', origin: 'http://127.0.0.1', heartbeatIntervalMs: 100,
  reconnect: { enabled: false } }
async function waitFor(predicate, name) {
  const deadline = Date.now() + 7000
  while (Date.now() < deadline) { const result = predicate(); if (result) return result; await new Promise(r => setTimeout(r, 20)) }
  throw new Error(`Timed out: ${name}`)
}
try {
  await terminal.connect({ ...options, clientRole: 'local_terminal' })
  await provider.connect({ ...options, clientRole: 'test_business_provider' })
  await waitFor(() => providerMessages.find(m => m.type === 'heartbeat.ack'), 'provider heartbeat after catalog')
  await waitFor(() => messages.find(m => m.type === 'heartbeat.ack'), 'runtime heartbeat')
  terminal._send('speech.transcript', { text: speech, isFinal: true, language: 'zh' }, { requestId: 'o6n-first-speech' })
  terminal._send('speech.transcript', { text: speech, isFinal: true, language: 'zh' }, { requestId: 'o6n-first-speech' })
  const confirmation = await waitFor(() => messages.find(m => m.type === 'confirmation.request'), 'confirmation')
  assert.equal(executions, 0)
  terminal.confirmTask(confirmation.payload.taskId, true)
  const complete = await waitFor(() => messages.find(m => m.type === 'task.status' && m.payload.state === 'COMPLETED'), 'result routed to requester')
  assert.equal(value, 'flood-analysis')
  assert.equal(executions, 1)
  assert.equal(complete.payload.taskId, confirmation.payload.taskId)
  terminal.undoLastAction(complete.payload.taskId)
  const undone = await waitFor(() => messages.find(m => m.type === 'task.undo.ack'), 'undo provider result')
  assert.equal(undone.payload.taskId, complete.payload.taskId)
  assert.equal(restores, 1)
  assert.equal(value, 'before')
  provider.disconnect()
  await new Promise(r => setTimeout(r, 100))
  terminal.reportSpeechTranscript('执行端断线后的请求')
  await waitFor(() => messages.find(m => m.type === 'task.error' && m.payload.errorCode === 'ACTION_NOT_FOUND'), 'provider unavailable is failure')
  terminal.disconnect()
  await terminal.connect({ ...options, clientRole: 'local_terminal' })
  await new Promise(r => setTimeout(r, 150))
  assert.equal(executions, 1) // reconnect never replays a completed request
  console.log(JSON.stringify({ test_only: true, passed: true, executions, restores,
    summary: complete.payload.summary, transcript: speech, confirmation: true, duplicate_blocked: true, unavailable_failed: true, reconnect_no_replay: true }))
} finally { terminal.disconnect(); provider.disconnect() }
