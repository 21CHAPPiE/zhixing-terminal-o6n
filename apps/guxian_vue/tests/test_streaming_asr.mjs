import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
const source = await fs.readFile(new URL('../src/services/streamingAsrClient.js', import.meta.url),'utf8')
const { StreamingAsrClient } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
class Socket {
  constructor() { this.readyState = 1; this.sent = [] }
  send(data) { this.sent.push(data) }
  close() { this.readyState = 3 }
  event(payload) { if (this.onmessage) this.onmessage({ data: JSON.stringify(payload) }) }
}
function event(kind, seq, text = '', final = false) {
  return { type: 'speech.transcript', sessionId: 's', requestId: kind === 'final' ? 's:1:final' : `s:${seq}`,
    payload: { event: kind, text, isFinal: final, sequence: seq, utterance: 1, utteranceId: 's:1', mock: false } }
}
async function connected(options = {}) {
  const socket = new Socket()
  const client = new StreamingAsrClient({ url: 'ws://127.0.0.1/ws/asr', socketFactory: () => socket, ...options })
  const starting = client.start(); socket.onopen(); socket.event(event('ready', 1)); await starting
  return { client, socket }
}
test('partial updates UI but final alone submits, with duplicate protection', async () => {
  const partial = [], final = []
  const { client, socket } = await connected({ onPartial: t => partial.push(t), onFinal: t => final.push(t) })
  socket.event(event('partial', 2, '你')); socket.event(event('partial', 3, '你好'))
  socket.event(event('partial', 4, '你好里县')); socket.event(event('partial', 5, '你好离线'))
  assert.deepEqual(partial, ['你','你好','你好里县','你好离线']); assert.equal(final.length, 0)
  socket.event(event('final', 6, '你好', true)); socket.event(event('final', 7, '你好', true))
  assert.deepEqual(final, ['你好']); client.cancel()
})
test('out of order, old session and false-final cannot execute', async () => {
  let count = 0
  const { client, socket } = await connected({ onFinal: () => count++ })
  socket.event(event('partial', 3, '好')); socket.event(event('final', 2, 'stale', true))
  socket.event({ ...event('final', 4, 'wrong session', true), sessionId: 'old' })
  socket.event(event('final', 4, 'not final', false)); assert.equal(count, 0); client.cancel()
})
test('cancel drops late results and sends existing control state', async () => {
  let count = 0
  const { client, socket } = await connected({ onFinal: () => count++ })
  client.cancel(); socket.event(event('final', 2, 'late', true)); assert.equal(count, 0)
  assert.equal(JSON.parse(socket.sent.at(-1)).payload.command, 'cancel')
})
test('binary frames include utterance and increasing input sequence', async () => {
  const { client, socket } = await connected()
  assert.ok(client.pushPCM(new Int16Array([12,34])))
  const view = new DataView(socket.sent.at(-1))
  assert.equal(view.getUint32(0,true),1); assert.equal(view.getUint32(4,true),1)
  assert.equal(view.getInt16(8,true),12); client.cancel()
})
test('cancelling before ready settles startup and rejects fake engine', async () => {
  const socket = new Socket(); const client = new StreamingAsrClient({ url:'ws://127.0.0.1',socketFactory:()=>socket })
  const pending = client.start(); client.cancel(); await assert.rejects(pending,/cancelled/)
  const other = new Socket(); const second = new StreamingAsrClient({ url:'ws://127.0.0.1',socketFactory:()=>other })
  const failed = second.start(); other.event({ ...event('ready',1),payload:{ ...event('ready',1).payload,mock:true } })
  await assert.rejects(failed,/invalid_asr_event/)
})

test('SDK source metadata cannot turn a partial into a final', async () => {
  const { AssistantClient } = await import('../../../packages/web-sdk/src/index.js')
  const sdk = new AssistantClient('stream-test'); let message
  sdk._send = (type, payload, metadata) => { message = { type, payload, metadata } }
  sdk.reportSpeechTranscript('partial', false, 'zh', { requestId:'stable-id', source:{ isFinal:true, text:'injected' } })
  assert.equal(message.payload.isFinal,false); assert.equal(message.payload.text,'partial')
  assert.equal(message.metadata.requestId,'stable-id')
})

test('browser-native timers retain the global receiver', async () => {
  const { TerminalInteraction } = await import('../src/services/terminalInteraction.js')
  const originalSet = globalThis.setInterval, originalClear = globalThis.clearInterval
  try {
    globalThis.setInterval = function () { assert.equal(this,globalThis); return 7 }
    globalThis.clearInterval = function (id) { assert.equal(this,globalThis); assert.equal(id,7) }
    const controller = new TerminalInteraction({})
    assert.equal(controller.setIntervalFn(()=>{},1000),7)
    controller.clearIntervalFn(7)
  } finally { globalThis.setInterval=originalSet;globalThis.clearInterval=originalClear }
})

test('disconnect and engine error reject pending final instead of fake silence', async () => {
  const first = await connected()
  const waiting = first.client.finish(); first.socket.onclose()
  await assert.rejects(waiting,/disconnected/)
  await assert.rejects(first.client.finish(),/disconnected/)
  const second = await connected()
  const pending = second.client.finish(); second.socket.event({ type:'error',payload:{errorCode:'engine_failure'} })
  await assert.rejects(pending,/engine_failure/)
})
