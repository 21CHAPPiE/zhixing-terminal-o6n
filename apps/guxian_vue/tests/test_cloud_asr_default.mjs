import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { test } from 'node:test'
const source = (await fs.readFile(new URL('../src/services/voiceService.js', import.meta.url), 'utf8'))
  .replace(/^import .*\n/gm, '')
const { VoiceService } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
test('default cloud ASR cannot request audio or contact the signing endpoint', async () => {
  delete process.env.VUE_APP_ENABLE_XFYUN_CLOUD_ASR
  const previous = globalThis.fetch
  globalThis.fetch = () => { throw new Error('Unexpected cloud request') }
  try {
    const voice = new VoiceService({ session: {} })
    assert.deepEqual(await voice.startListening(), { ok: false, reason: 'cloud_asr_disabled' })
    await assert.rejects(voice._getWsUrl(), /讯飞云端识别默认关闭/)
  } finally { globalThis.fetch = previous }
})
