import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { test } from 'node:test'
const file = new URL('../src/services/voiceService.js', import.meta.url)
let source = await fs.readFile(file, 'utf8')
source = source.replace(/^import .*\n/gm, '')
const { VoiceService } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
const session = { releaseAudio() {}, getStatus() { return {} } }
function voice() { return new VoiceService({ session, localSpeech: true, halfDuplex: true }) }
test('real flag required and transcript submitted once through existing callback', async () => {
  const v = voice(); const received = []
  v.onSubmit(text => received.push(text))
  globalThis.fetch = async url => {
    assert.equal(url, '/api/local-speech/transcriptions')
    return { ok: true, json: async () => ({ text: '真实模型结果夹具', mock: false }) }
  }
  await v.transcribeFile(new Blob(['test fixture']))
  assert.deepEqual(received, ['真实模型结果夹具'])
  assert.equal(v._useRock5aTTS, false)
})
test('late response after cancellation never submits', async () => {
  const v = voice(); let finish; let count = 0
  v.onSubmit(() => count++)
  globalThis.fetch = () => new Promise(resolve => { finish = resolve })
  const pending = v.transcribeFile(new Blob(['test fixture']))
  v.stopListening()
  finish({ ok: true, json: async () => ({ text: 'stale', mock: false }) })
  assert.equal(await pending, null); assert.equal(count, 0)
})
test('silence has no transcript and mock output is rejected', async () => {
  const v = voice(); let count = 0; v.onSubmit(() => count++)
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ text: '', mock: false }) })
  await v.transcribeFile(new Blob(['silence fixture'])); assert.equal(count, 0)
  globalThis.fetch = async () => ({ ok: true, json: async () => ({ text: 'fake', mock: true }) })
  await assert.rejects(v.transcribeFile(new Blob(['mock fixture'])), /not_real/)
})
test('local mode explicitly refuses unverified microphone path', async () => {
  assert.equal((await voice().startListening()).reason, 'local_file_input_only')
})
test('stopping TTS aborts generation and stops old WebAudio source', () => {
  const v = voice(); let stopped = 0; const controller = new AbortController()
  v._ttsSource = { stop() { stopped++ } }; v._ttsAbortController = controller
  v.stopSpeaking(); assert.equal(stopped, 1); assert.equal(controller.signal.aborted, true)
})

test('suspended browser output cannot report playback success', async () => {
  const v = voice(); v._isSpeaking = true
  globalThis.window = { AudioContext: class {
    constructor() { this.state = 'suspended' }
    async resume() {}
    async decodeAudioData() { return {} }
    createBufferSource() { throw new Error('must not start suspended output') }
  } }
  assert.equal(await v._playLocally(new ArrayBuffer(4)), false)
  assert.equal(v.isSpeaking, false)
})
