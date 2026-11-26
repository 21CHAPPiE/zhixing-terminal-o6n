import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const runtimeSource = await readFile(
  new URL('../src/services/competitionRuntime.js', import.meta.url), 'utf8',
)
const { isCompetitionRuntimeEnabled } = await import(
  `data:text/javascript;base64,${Buffer.from(runtimeSource).toString('base64')}`
)
const smartOrbSource = await readFile(
  new URL('../src/components/SmartOrb.vue', import.meta.url), 'utf8',
)
const appSource = await readFile(
  new URL('../src/App.vue', import.meta.url), 'utf8',
)

test('competition runtime defaults on and supports explicit rollback', () => {
  assert.equal(isCompetitionRuntimeEnabled({}), true)
  assert.equal(isCompetitionRuntimeEnabled({ VUE_APP_COMPETITION_RUNTIME_ENABLED: 'true' }), true)
  assert.equal(isCompetitionRuntimeEnabled({ VUE_APP_COMPETITION_RUNTIME_ENABLED: 'false' }), false)
  assert.equal(isCompetitionRuntimeEnabled({ VUE_APP_COMPETITION_RUNTIME_ENABLED: '0' }), false)
})

test('interim transcript remains display-only', () => {
  const interimBlock = smartOrbSource.split('this.voiceService.onRecognized', 2)[1]
    .split('this.voiceService.onSubmit', 1)[0]
  assert.ok(interimBlock.includes('this._interimText = text'))
  assert.ok(!interimBlock.includes('reportSpeechTranscript'))
})

test('final transcript has mutually exclusive production and rollback branches', () => {
  const finalBlock = smartOrbSource.split('this.voiceService.onSubmit', 2)[1]
    .split('this.voiceService.onCommand', 1)[0]
  const production = finalBlock.split('if (isCompetitionRuntimeEnabled())', 2)[1]
    .split('// Rollback mode', 1)[0]
  const rollback = finalBlock.split('// Rollback mode', 2)[1]
  assert.ok(production.includes('targetedQuery && targetedQuery.prompt'))
  assert.ok(production.includes("this.$emit('speech-transcript', text, 'zh')"))
  assert.ok(production.includes('return'))
  assert.ok(!production.includes('_processInput'))
  assert.ok(rollback.includes('this._processInput(text)'))
})

test('manual transcript uses the same runtime speech event in production mode', () => {
  const submitBlock = smartOrbSource.split('async handleTextSubmit()', 2)[1]
    .split('_scrollChat()', 1)[0]
  const production = submitBlock.split('if (isCompetitionRuntimeEnabled())', 2)[1]
    .split('this._processInput', 1)[0]
  assert.ok(production.includes("'speech-transcript'"))
  assert.ok(production.includes('targetedQuery && targetedQuery.prompt ? targetedQuery.prompt : text'))
  assert.ok(production.includes("'zh'"))
  assert.ok(production.includes('return'))
  assert.ok(appSource.includes('@speech-transcript="sendAssistantTranscript"'))
  assert.ok(appSource.includes('this.assistant.reportSpeechTranscript(text, true, language, metadata)'))
  assert.ok(appSource.includes('requestId: transcriptMetadata?.requestId'))
})
