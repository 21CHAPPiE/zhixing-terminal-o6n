import assert from 'node:assert/strict'
import test from 'node:test'

import { AssistantClient, validateSchema } from '../src/index.js'

class MockWebSocket {
  static OPEN = 1

  constructor(url) {
    this.url = url
    this.readyState = MockWebSocket.OPEN
    this.sentMessages = []
    queueMicrotask(() => this.onopen?.())
  }

  send(data) { this.sentMessages.push(JSON.parse(data)) }
  close() { this.readyState = 3 }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
}

test('recursive schema validation rejects nested and unexpected values', () => {
  const schema = {
    type: 'object',
    additionalProperties: false,
    required: ['target', 'hours'],
    properties: {
      target: {
        type: 'object',
        additionalProperties: false,
        required: ['id'],
        properties: { id: { type: 'string', minLength: 1 } },
      },
      hours: { const: 6 },
    },
  }
  assert.equal(validateSchema({ target: { id: 'dynamic-id' }, hours: 6 }, schema).valid, true)
  assert.equal(validateSchema({ target: { id: '' }, hours: 5, extra: true }, schema).valid, false)
})

test('client reports real action output and rejects unregistered actions', async () => {
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = MockWebSocket
  try {
    const client = new AssistantClient('sdk-test')
    client.registerAction({
      name: 'test.execute',
      description: 'test',
      inputSchema: {
        type: 'object',
        additionalProperties: false,
        required: ['id'],
        properties: { id: { type: 'string', minLength: 1 } },
      },
      outputSchema: { type: 'object' },
      riskLevel: 'read',
      timeout: 1000,
      execute: async args => ({ success: true, output: { id: args.id } }),
    })
    await client.connect({ url: 'ws://127.0.0.1:8770', clientRole: 'business_dashboard', reconnect: { enabled: false } })
    const ws = client._ws

    ws.receive({ type: 'action.invoke', requestId: 'invoke-ok', payload: { taskId: 'ok', rootTaskId: 'ok', revision: 1, actionName: 'test.execute', arguments: { id: 'runtime-id' } } })
    ws.receive({ type: 'action.invoke', requestId: 'invoke-missing', payload: { taskId: 'missing', rootTaskId: 'missing', revision: 1, actionName: 'test.missing', arguments: {} } })
    await new Promise(resolve => setTimeout(resolve, 0))

    const ok = ws.sentMessages.find(message => message.type === 'action.result' && message.payload.taskId === 'ok')
    const missing = ws.sentMessages.find(message => message.type === 'action.result' && message.payload.taskId === 'missing')
    assert.deepEqual(ok.payload.output, { id: 'runtime-id' })
    assert.equal(ok.correlationId, 'invoke-ok')
    assert.equal(ok.payload.rootTaskId, 'ok')
    assert.equal(ok.payload.revision, 1)
    assert.equal(missing.payload.errorCode, 'ACTION_NOT_FOUND')
    assert.equal(missing.correlationId, 'invoke-missing')
    client.disconnect()
  } finally {
    globalThis.WebSocket = previousWebSocket
  }
})
