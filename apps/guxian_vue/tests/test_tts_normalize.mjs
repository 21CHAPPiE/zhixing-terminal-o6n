/**
 * Tests for the TTS text normalization utility.
 * Run: node guxian_vue/tests/test_tts_normalize.mjs
 */

import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const normalizeSource = await readFile(
  new URL('../src/utils/ttsNormalize.js', import.meta.url), 'utf8',
)
const { normalizeForTTS } = await import(
  `data:text/javascript;base64,${Buffer.from(normalizeSource).toString('base64')}`
)

test('normalizeForTTS returns empty string for falsy input', () => {
  assert.equal(normalizeForTTS(''), '')
  assert.equal(normalizeForTTS(null), '')
  assert.equal(normalizeForTTS(undefined), '')
})

test('normalizeForTTS reads unit symbols as Chinese words', () => {
  assert.equal(normalizeForTTS('流量 120m3/s'), '流量 120立方米每秒')
  assert.equal(normalizeForTTS('库容 5亿m3'), '库容 5亿立方米')
  assert.equal(normalizeForTTS('面积 30km2'), '面积 30平方千米')
  assert.equal(normalizeForTTS('装机 50 MW'), '装机 50 兆瓦')
  assert.equal(normalizeForTTS('浊度 12 NTU'), '浊度 12 浊度单位')
})

test('normalizeForTTS trims trailing zeros from decimals', () => {
  assert.equal(normalizeForTTS('水位616.420米'), '水位616.42米')
  assert.equal(normalizeForTTS('流速3.00米'), '流速3米')
})

test('normalizeForTTS drops trailing metadata sections', () => {
  const raw = '当前水位正常，同步指标：水位616.42米，流量120m3/s，含沙量2kg/m3'
  assert.equal(normalizeForTTS(raw), '当前水位正常')
})

test('normalizeForTTS converts pause punctuation for smoother reading', () => {
  assert.equal(normalizeForTTS('水位正常、流量稳定；库容充足'), '水位正常，流量稳定，库容充足')
})

test('normalizeForTTS truncates overly long text at the first sentence', () => {
  const longText = '关键结论。' + '这是补充说明文字，用于填充长度。'.repeat(10)
  const result = normalizeForTTS(longText)
  assert.ok(result.length <= 120)
  assert.equal(result, '关键结论。')
})
