import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'


const repoRoot = new URL('../../../', import.meta.url)
const sdkUrl = new URL('packages/web-sdk/src/index.js', repoRoot)
const { AssistantClient } = await import(sdkUrl.href)
const actionCatalog = JSON.parse(await readFile(new URL('schemas/actions/catalog.json', repoRoot), 'utf8'))
const commonSchema = JSON.parse(await readFile(new URL('schemas/actions/common.schema.json', repoRoot), 'utf8'))

let importSequence = 0

async function importService(relativePath, replacements = []) {
  let source = await readFile(new URL(relativePath, import.meta.url), 'utf8')
  for (const [pattern, replacement] of replacements) source = source.replace(pattern, replacement)
  importSequence += 1
  return import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}#golden-${importSequence}`)
}

const { GesturePointerBinding } = await importService('../src/services/gesturePointerBinding.js')
const actionsModule = await importService('../src/services/assistantActions.js', [
  ["import { validateSchema } from '@multimodal/web-sdk'", `import { validateSchema } from '${sdkUrl.href}'`],
  ["import actionCatalog from '../../../../schemas/actions/catalog.json'", `const actionCatalog = ${JSON.stringify(actionCatalog)}`],
  ["import actionSchemaDocument from '../../../../schemas/actions/common.schema.json'", `const actionSchemaDocument = ${JSON.stringify(commonSchema)}`],
  ["import { runFloodAnalysisStrict } from './hydroService.js'", "const runFloodAnalysisStrict = async () => { throw new Error('explicit test adapter required') }"],
])

const GOLDEN_TEXT = '分析这里未来6小时的淹没风险'
const TASK_ID = 'task-golden-acceptance'
const target = {
  objectId: 'reservoir-cesium-pick-501',
  objectType: 'reservoir',
  displayName: 'Cesium命中水库501',
}

function analysisFixture(receivedTarget) {
  return {
    analysisId: `analysis-${receivedTarget.objectId}`,
    target: receivedTarget,
    horizonHours: 6,
    source: {
      kind: 'fastapi',
      service: 'acceptance-existing-flood-service-adapter',
      endpoint: '/hydro/flood-analysis',
      requestId: `api-${receivedTarget.objectId}`,
    },
    range: {
      type: 'FeatureCollection',
      features: [{
        type: 'Feature',
        id: `range-${receivedTarget.objectId}`,
        geometry: {
          type: 'Polygon',
          coordinates: [[[110, 34], [110.1, 34], [110, 34]]],
        },
        properties: { timestepHours: 6, riskLevel: 'high' },
      }],
    },
    metrics: {
      riskLevel: 'high',
      maxInundationAreaKm2: 1.25,
      generatedAt: '2026-07-27T00:00:00Z',
    },
  }
}

function createScene(page) {
  return {
    assistantPickPointerTarget(screenX, screenY) {
      assert.equal(screenX, 0.42)
      assert.equal(screenY, 0.33)
      return { ...target }
    },
    async assistantShowFloodRange(analysis) {
      const snapshot = structuredClone(page)
      page.activeLayers.push(`layer-${analysis.analysisId}`)
      page.analysisId = analysis.analysisId
      return {
        analysisId: analysis.analysisId,
        layerIds: [`layer-${analysis.analysisId}`],
        renderedFeatureCount: 1,
        snapshot,
      }
    },
    async assistantUndoShowRange(snapshot) {
      page.activeLayers = [...snapshot.activeLayers]
      page.analysisId = snapshot.analysisId
    },
  }
}

function attachOpenSocket(client, sent) {
  client._sessionId = 'competition-session'
  client._ws = {
    readyState: 1,
    send(data) { sent.push(JSON.parse(data)) },
  }
}

function messages(sent, type) {
  return sent.filter(message => message.type === type)
}

test('Vue/Cesium -> Web SDK黄金边界保持业务对象、动作顺序、request_id和undo快照', async () => {
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = { OPEN: 1 }
  try {
    const sent = []
    const page = { activeLayers: ['baseline-layer'], analysisId: 'baseline-analysis' }
    const scene = createScene(page)
    const client = new AssistantClient('business-dashboard-acceptance')
    attachOpenSocket(client, sent)

    actionsModule.registerCompetitionActionsOnce(client, {
      getScene: () => scene,
      tokenFactory: action => `${action}:golden-undo`,
      runAnalysis: async args => ({ success: true, analysis: analysisFixture(args.target) }),
    })
    sent.length = 0

    const binding = new GesturePointerBinding({
      assistant: client,
      getScene: () => scene,
      now: () => 1760000000000,
      setTimer: () => 1,
      clearTimer: () => {},
    })
    const rawFrame = {
      gesture_name: 'Pointing_Up',
      confidence: 0.96,
      stable_track_id: 37,
      handedness: 'right',
      screen_x: 0.42,
      screen_y: 0.33,
      timestamp: 1760000000000,
    }
    assert.equal(rawFrame.objectId, undefined)
    const pick = binding.handleFrame({
      x: rawFrame.screen_x,
      y: rawFrame.screen_y,
      confidence: rawFrame.confidence,
      timestamp: rawFrame.timestamp,
    })
    assert.equal(pick.status, 'reported')
    const pointerMessage = messages(sent, 'pointer.update').at(-1)
    assert.equal(pointerMessage.payload.objectId, target.objectId)
    assert.equal(pointerMessage.payload.screenX, rawFrame.screen_x)

    client.reportSpeechTranscript(GOLDEN_TEXT, true, 'zh')
    client.confirmTask(TASK_ID, true)

    client._handleMessage(JSON.stringify({
      type: 'action.invoke',
      requestId: 'invoke-analysis-request',
      payload: {
        taskId: TASK_ID,
        conversationId: 'conversation-golden-acceptance',
        rootTaskId: TASK_ID,
        parentTaskId: null,
        revision: 1,
        idempotencyKey: `${TASK_ID}:1:flood.runAnalysis`,
        actionName: 'flood.runAnalysis',
        arguments: {
          target,
          horizonHours: 6,
          confirmationId: 'confirmation-golden-501',
          analysisRequestId: 'analysis-request-golden-501',
        },
      },
    }))
    await new Promise(resolve => setTimeout(resolve, 0))
    const analysisResult = messages(sent, 'action.result').at(-1)
    assert.equal(analysisResult.payload.taskId, TASK_ID)
    assert.equal(analysisResult.payload.actionName, 'flood.runAnalysis')
    assert.equal(analysisResult.correlationId, 'invoke-analysis-request')
    assert.equal(analysisResult.payload.rootTaskId, TASK_ID)
    assert.equal(analysisResult.payload.revision, 1)
    assert.equal(analysisResult.payload.output.analysis.target.objectId, target.objectId)

    client._handleMessage(JSON.stringify({
      type: 'action.invoke',
      requestId: 'invoke-range-request',
      payload: {
        taskId: TASK_ID,
        conversationId: 'conversation-golden-acceptance',
        rootTaskId: TASK_ID,
        parentTaskId: null,
        revision: 1,
        idempotencyKey: `${TASK_ID}:1:flood.showRange`,
        actionName: 'flood.showRange',
        arguments: { analysis: analysisResult.payload.output.analysis },
      },
    }))
    await new Promise(resolve => setTimeout(resolve, 0))
    const actionResults = messages(sent, 'action.result')
    assert.deepEqual(actionResults.map(item => item.payload.actionName), [
      'flood.runAnalysis', 'flood.showRange',
    ])
    assert.ok(actionResults.every(item => item.payload.taskId === TASK_ID))
    assert.deepEqual(actionResults.map(item => item.correlationId), [
      'invoke-analysis-request', 'invoke-range-request',
    ])
    assert.equal(new Set(actionResults.map(item => item.requestId)).size, 2)
    assert.equal(page.analysisId, `analysis-${target.objectId}`)

    const undoToken = actionResults[1].payload.undoToken
    client._handleMessage(JSON.stringify({
      type: 'task.undo.ack',
      requestId: 'undo-ack-request',
      payload: { taskId: TASK_ID, actionName: 'flood.showRange', undoToken },
    }))
    await new Promise(resolve => setTimeout(resolve, 0))
    assert.deepEqual(page, {
      activeLayers: ['baseline-layer'],
      analysisId: 'baseline-analysis',
    })

    const requestIds = sent.map(item => item.requestId)
    assert.equal(requestIds.length, new Set(requestIds).size)
    assert.equal(messages(sent, 'speech.transcript').length, 1)
    assert.equal(messages(sent, 'confirmation.response').length, 1)
    assert.equal(actionResults.length, 2)
    binding.dispose()
  } finally {
    globalThis.WebSocket = previousWebSocket
  }
})
