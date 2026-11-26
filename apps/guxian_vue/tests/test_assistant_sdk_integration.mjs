import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { pathToFileURL } from 'node:url'

const repoRoot = new URL('../../../', import.meta.url)
const sdkUrl = new URL('packages/web-sdk/src/index.js', repoRoot)
const { AssistantClient } = await import(sdkUrl.href)

const actionCatalog = JSON.parse(await readFile(new URL('schemas/actions/catalog.json', repoRoot), 'utf8'))
const commonSchema = JSON.parse(await readFile(new URL('schemas/actions/common.schema.json', repoRoot), 'utf8'))

let serviceImportSequence = 0

async function importVueService(relativePath, replacements) {
  let source = await readFile(new URL(relativePath, import.meta.url), 'utf8')
  for (const [pattern, replacement] of replacements) source = source.replace(pattern, replacement)
  serviceImportSequence += 1
  return import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}#instance-${serviceImportSequence}`)
}

const actionsModule = await importVueService('../src/services/assistantActions.js', [
  ["import { validateSchema } from '@multimodal/web-sdk'", `import { validateSchema } from '${sdkUrl.href}'`],
  ["import actionCatalog from '../../../../schemas/actions/catalog.json'", `const actionCatalog = ${JSON.stringify(actionCatalog)}`],
  ["import actionSchemaDocument from '../../../../schemas/actions/common.schema.json'", `const actionSchemaDocument = ${JSON.stringify(commonSchema)}`],
  ["import { runFloodAnalysisStrict } from './hydroService.js'", "const runFloodAnalysisStrict = async () => { throw Object.assign(new Error('analysis adapter not supplied'), { code: 'ANALYSIS_SERVICE_UNAVAILABLE' }) }"],
])

const expectedActions = [
  'cesium.selectObject',
  'ui.openPanel',
  'flood.runAnalysis',
  'flood.showRange',
  'ui.clearAnalysis',
]

const target = {
  objectId: 'reservoir-runtime-42',
  objectType: 'reservoir',
  displayName: '动态水库 42',
}

const analysis = {
  analysisId: 'analysis-runtime-42',
  target,
  horizonHours: 6,
  source: {
    kind: 'fastapi',
    service: 'configured-flood-service',
    endpoint: '/configured/flood/analysis',
    requestId: 'request-runtime-42',
  },
  range: {
    type: 'FeatureCollection',
    features: [{
      type: 'Feature',
      id: 'range-runtime-42',
      geometry: {
        type: 'Polygon',
        coordinates: [[[110, 34], [110.1, 34], [110.1, 34.1], [110, 34]]],
      },
      properties: {
        timestepHours: 6,
        riskLevel: 'high',
        waterDepthMeters: 1.3,
      },
    }],
  },
  metrics: {
    riskLevel: 'high',
    maxInundationAreaKm2: 3.2,
    generatedAt: '2026-07-27T12:00:00Z',
  },
}

function createSceneDouble(calls) {
  return {
    async assistantSelectObject(receivedTarget, locate) {
      calls.push(['select', receivedTarget, locate])
      return { selectedTarget: receivedTarget, located: locate, previousTarget: null, snapshot: { selection: 'before' } }
    },
    async assistantRestoreSelection(snapshot) { calls.push(['restore-selection', snapshot]) },
    async assistantOpenPanel(panelId, focus) {
      calls.push(['open-panel', panelId, focus])
      return { opened: true, wasAlreadyOpen: false, snapshot: { panel: 'before' } }
    },
    async assistantRestorePanel(snapshot) { calls.push(['restore-panel', snapshot]) },
    async assistantShowFloodRange(receivedAnalysis) {
      calls.push(['show-range', receivedAnalysis])
      return {
        analysisId: receivedAnalysis.analysisId,
        layerIds: ['range-runtime-42'],
        renderedFeatureCount: 1,
        snapshot: { layer: 'before' },
      }
    },
    async assistantUndoShowRange(snapshot) { calls.push(['undo-show-range', snapshot]) },
    async assistantClearAnalysis(analysisId) {
      calls.push(['clear-analysis', analysisId])
      return { analysisId, clearedLayerIds: ['range-runtime-42'], snapshot: { dataSource: 'preserved' } }
    },
    async assistantRestoreAnalysis(snapshot) { calls.push(['restore-analysis', snapshot]) },
  }
}

test('正式动作只注册冻结的五个名称，重复初始化不会重复注册', () => {
  const client = new AssistantClient('business-dashboard-test')
  const scene = createSceneDouble([])
  const options = { getScene: () => scene, runAnalysis: async () => ({ success: true, analysis }) }
  const first = actionsModule.registerCompetitionActionsOnce(client, options)
  const second = actionsModule.registerCompetitionActionsOnce(client, options)

  assert.equal(first, second)
  assert.deepEqual(client.getRegisteredActions(), expectedActions)
  assert.equal(new Set(client.getRegisteredActions()).size, 5)
})

test('五个动作调用正式 Vue/Cesium 方法和注入的真实分析适配器', async () => {
  const calls = []
  const apiCalls = []
  const scene = createSceneDouble(calls)
  const { actions } = actionsModule.createCompetitionActionRegistrations({
    getScene: () => scene,
    tokenFactory: name => `${name}:test-undo`,
    runAnalysis: async payload => {
      apiCalls.push(payload)
      return { success: true, analysis }
    },
  })
  const byName = new Map(actions.map(action => [action.name, action]))

  assert.equal((await byName.get('cesium.selectObject').execute({ target, locate: true }, { taskId: 'select-task' })).success, true)
  assert.equal((await byName.get('ui.openPanel').execute({ panelId: 'flood-analysis', focus: true }, { taskId: 'panel-task' })).success, true)
  assert.equal((await byName.get('flood.runAnalysis').execute({
    target,
    horizonHours: 6,
    confirmationId: 'confirmation-runtime-42',
    analysisRequestId: 'request-runtime-42',
  })).success, true)
  assert.equal((await byName.get('flood.showRange').execute({ analysis }, { taskId: 'show-task' })).success, true)
  assert.equal((await byName.get('ui.clearAnalysis').execute({ analysisId: analysis.analysisId }, { taskId: 'clear-task' })).success, true)

  assert.deepEqual(calls.map(call => call[0]), ['select', 'open-panel', 'show-range', 'clear-analysis'])
  assert.equal(apiCalls.length, 1)
  assert.equal(apiCalls[0].target.objectId, target.objectId)
  assert.equal(apiCalls[0].horizonHours, 6)
})

test('ui.clearAnalysis undo 使用任务快照恢复页面状态', async () => {
  const calls = []
  const { actions } = actionsModule.createCompetitionActionRegistrations({
    getScene: () => createSceneDouble(calls),
    tokenFactory: () => 'clear-action-token',
  })
  const clear = actions.find(action => action.name === 'ui.clearAnalysis')
  const result = await clear.execute({ analysisId: analysis.analysisId }, { taskId: 'clear-task' })

  assert.equal(result.undoToken, 'clear-action-token')
  await clear.undo({ taskId: 'clear-task', undoToken: 'runtime-generated-token' })
  assert.deepEqual(calls.at(-1), ['restore-analysis', { dataSource: 'preserved' }])
  await assert.rejects(() => clear.undo({ taskId: 'clear-task' }), error => error.code === 'UNDO_UNAVAILABLE')
})

test('SDK 兼容运行时 undo.<action> 通知但不注册第六个动作', async () => {
  const calls = []
  const client = new AssistantClient('undo-compatibility-test')
  actionsModule.registerCompetitionActionsOnce(client, {
    getScene: () => createSceneDouble(calls),
    tokenFactory: () => 'clear-action-token',
  })
  const clear = client._actions.get('ui.clearAnalysis')
  await clear.execute({ analysisId: analysis.analysisId }, { taskId: 'clear-task' })

  client._handleMessage(JSON.stringify({
    type: 'action.invoke',
    payload: {
      taskId: 'clear-task',
      actionName: 'undo.ui.clearAnalysis',
      arguments: {},
      undoToken: 'clear-action-token',
    },
  }))
  await new Promise(resolve => setTimeout(resolve, 0))

  assert.deepEqual(calls.at(-1), ['restore-analysis', { dataSource: 'preserved' }])
  assert.deepEqual(client.getRegisteredActions(), expectedActions)
})

class MockWebSocket {
  static OPEN = 1
  static instances = []

  constructor(url) {
    this.url = url
    this.readyState = MockWebSocket.OPEN
    this.sentMessages = []
    MockWebSocket.instances.push(this)
    queueMicrotask(() => this.onopen?.())
  }

  send(data) { this.sentMessages.push(JSON.parse(data)) }
  close() { this.readyState = 3 }
  receive(message) { this.onmessage?.({ data: JSON.stringify(message) }) }
}

test('SDK 拒绝未注册动作和不符合冻结 Schema 的参数', async () => {
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = MockWebSocket
  try {
    const client = new AssistantClient('schema-test')
    const scene = createSceneDouble([])
    actionsModule.registerCompetitionActionsOnce(client, { getScene: () => scene })
    await client.connect({ url: 'ws://127.0.0.1:8770', reconnect: { enabled: false } })
    const ws = client._ws

    ws.receive({ type: 'action.invoke', payload: { taskId: 'unknown-task', actionName: 'unknown.action', arguments: {} } })
    ws.receive({
      type: 'action.invoke',
      payload: {
        taskId: 'bad-schema-task',
        actionName: 'flood.runAnalysis',
        arguments: { target, horizonHours: 5, confirmationId: 'confirm', analysisRequestId: 'request' },
      },
    })
    await new Promise(resolve => setTimeout(resolve, 0))

    const results = ws.sentMessages.filter(message => message.type === 'action.result')
    assert.equal(results.find(message => message.payload.taskId === 'unknown-task').payload.errorCode, 'ACTION_NOT_FOUND')
    assert.equal(results.find(message => message.payload.taskId === 'bad-schema-task').payload.errorCode, 'SCHEMA_INVALID')
    client.disconnect()
  } finally {
    globalThis.WebSocket = previousWebSocket
  }
})

test('重连握手上报的 action.catalog 始终恰好包含五个动作', () => {
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = MockWebSocket
  try {
    const client = new AssistantClient('reconnect-test')
    const scene = createSceneDouble([])
    actionsModule.registerCompetitionActionsOnce(client, { getScene: () => scene })
    const sentMessages = []
    client._ws = { readyState: 1, send: data => sentMessages.push(JSON.parse(data)) }

    client._handleMessage(JSON.stringify({ type: 'client.ready', payload: { sessionId: 'session-1' } }))
    client._handleMessage(JSON.stringify({ type: 'client.ready', payload: { sessionId: 'session-2' } }))

    const catalogs = sentMessages.filter(message => message.type === 'action.catalog')
    assert.equal(catalogs.length, 2)
    for (const catalog of catalogs) {
      assert.deepEqual(catalog.payload.actions.map(action => action.name), expectedActions)
      assert.equal(new Set(catalog.payload.actions.map(action => action.name)).size, 5)
    }
  } finally {
    globalThis.WebSocket = previousWebSocket
  }
})

test('正式 App 使用单例 SDK，Competition 页面不再拥有连接和注册职责', async () => {
  const app = await readFile(new URL('../src/App.vue', import.meta.url), 'utf8')
  const competition = await readFile(new URL('../src/components/competition/CompetitionGoldenTask.vue', import.meta.url), 'utf8')
  const scene = await readFile(new URL('../src/components/CesiumScene.vue', import.meta.url), 'utf8')

  assert.match(app, /assistant:\s*getAssistantClient\(\)/)
  assert.match(app, /registerCompetitionActionsOnce\(this\.assistant/)
  assert.match(app, /connectAssistant:\s*connectAssistantClient/)
  assert.match(app, /await this\._connectionCoordinator\.connect\(context\)/)
  assert.match(app, /disconnectAssistantClient\(\)/)
  assert.doesNotMatch(app, /new\s+AssistantClient/)
  assert.doesNotMatch(competition, /new\s+AssistantClient|registerAction\(|\.connect\(/)
  assert.match(competition, /process\.env\.NODE_ENV\s*!==\s*'production'/)
  for (const method of ['assistantSelectObject', 'assistantOpenPanel', 'assistantShowFloodRange', 'assistantClearAnalysis', 'assistantRestoreAnalysis']) {
    assert.match(scene, new RegExp(`async\\s+${method}\\(`))
  }
})

test('上下文上报包含正式字段并对重复状态去重', async () => {
  process.env.VUE_APP_ASSISTANT_CLIENT_ROLE = 'business_dashboard'
  const clientModule = await importVueService('../src/services/assistantClient.js', [
    ["import { AssistantClient } from '@multimodal/web-sdk'", `import { AssistantClient } from '${sdkUrl.href}'`],
    ["import { assertBrowserWebSocketPolicy, redactConnectionUrl } from './rock5aConnectionContext.js'", "const assertBrowserWebSocketPolicy = () => true; const redactConnectionUrl = value => value"],
  ])
  assert.equal(clientModule.getAssistantClient(), clientModule.getAssistantClient())
  const updates = []
  const fakeClient = {
    isConnected: true,
    updateContext: context => updates.push(context),
  }
  const reporter = clientModule.createAssistantContextReporter(fakeClient, 0)
  const context = {
    route: '/dashboard',
    selectedObject: target,
    activePanel: 'flood-analysis',
    activeLayers: ['range-runtime-42'],
    mapView: { longitude: 110, latitude: 34, height: 1200 },
  }

  assert.equal(reporter.report(context), true)
  assert.equal(reporter.report({ ...context }), false)
  assert.equal(updates.length, 1)
  assert.equal(updates[0].clientRole, 'business_dashboard')
  assert.deepEqual(Object.keys(updates[0]).sort(), ['activeLayers', 'activePanel', 'clientRole', 'mapView', 'route', 'selectedObject'])

  fakeClient.isConnected = false
  assert.equal(reporter.report({ ...context, route: '/analysis' }), false)
  assert.equal(updates.length, 1)
  fakeClient.isConnected = true
  assert.equal(reporter.report({ ...context, route: '/analysis' }), true)
  assert.equal(updates.length, 2)
  reporter.dispose()
})

test('正式连接配置拒绝 8780 演示服务且不会创建 WebSocket', async () => {
  process.env.NODE_ENV = 'development'
  process.env.VUE_APP_ASSISTANT_WS_URL = 'ws://127.0.0.1:8780'
  const module = await importVueService('../src/services/assistantClient.js', [
    ["import { AssistantClient } from '@multimodal/web-sdk'", `import { AssistantClient } from '${sdkUrl.href}'`],
    ["import { assertBrowserWebSocketPolicy, redactConnectionUrl } from './rock5aConnectionContext.js'", "const assertBrowserWebSocketPolicy = () => true; const redactConnectionUrl = value => value"],
  ])
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = MockWebSocket
  MockWebSocket.instances.length = 0
  try {
    await assert.rejects(module.connectAssistantClient(), error => error.code === 'DEMO_SERVICE_FORBIDDEN')
    assert.equal(MockWebSocket.instances.length, 0)
  } finally {
    module.disconnectAssistantClient()
    globalThis.WebSocket = previousWebSocket
    delete process.env.VUE_APP_ASSISTANT_WS_URL
    delete process.env.NODE_ENV
  }
})

test('生产模式不使用 127.0.0.1 Assistant 环境默认值', async () => {
  process.env.NODE_ENV = 'production'
  process.env.VUE_APP_ASSISTANT_WS_URL = 'ws://127.0.0.1:8770'
  delete process.env.VUE_APP_ASSISTANT_MANUAL_OVERRIDE_ENABLED
  const module = await importVueService('../src/services/assistantClient.js', [
    ["import { AssistantClient } from '@multimodal/web-sdk'", `import { AssistantClient } from '${sdkUrl.href}'`],
    ["import { assertBrowserWebSocketPolicy, redactConnectionUrl } from './rock5aConnectionContext.js'", "const assertBrowserWebSocketPolicy = () => true; const redactConnectionUrl = value => value"],
  ])
  const previousWebSocket = globalThis.WebSocket
  globalThis.WebSocket = MockWebSocket
  MockWebSocket.instances.length = 0
  try {
    assert.equal(await module.connectAssistantClient(), false)
    assert.equal(MockWebSocket.instances.length, 0)
  } finally {
    module.disconnectAssistantClient()
    globalThis.WebSocket = previousWebSocket
    delete process.env.NODE_ENV
    delete process.env.VUE_APP_ASSISTANT_WS_URL
  }
})
