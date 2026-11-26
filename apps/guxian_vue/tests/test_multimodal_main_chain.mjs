import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const moduleCache = new Map()

async function getModuleDataUri(relativePath, baseUrl) {
  const fileUrl = new URL(relativePath, baseUrl).href
  let source = await readFile(new URL(fileUrl), 'utf8')
  const matches = [...source.matchAll(/from\s+['"](\.[^'"]+)['"]/g)]
  for (const match of matches) {
    const childRel = match[1]
    const childDataUri = await getModuleDataUri(childRel, fileUrl)
    source = source.replaceAll(`from '${childRel}'`, `from '${childDataUri}'`)
    source = source.replaceAll(`from "${childRel}"`, `from '${childDataUri}'`)
  }
  return `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
}

async function importSource(relativePath, baseUrl = import.meta.url) {
  const fileUrl = new URL(relativePath, baseUrl).href
  if (moduleCache.has(fileUrl)) return moduleCache.get(fileUrl)
  const dataUri = await getModuleDataUri(relativePath, baseUrl)
  const mod = await import(dataUri)
  moduleCache.set(fileUrl, mod)
  return mod
}

const { GESTURE_INTERACTION_CONFIG } = await importSource('../src/services/gestureConfig.js')
const { ReservoirTargetResolver, RESERVOIR_TARGET_STATES } = await importSource('../src/services/reservoirTargetResolver.js')
const { MultimodalContextStore } = await importSource('../src/services/multimodalContext.js')
const { resolveTargetedIntent, INTENT_TYPES } = await importSource('../src/services/targetedIntentResolver.js')
const { createForecastTaskForReservoir } = await importSource('../src/components/competition/taskAdapterRegistry.js')

let now = 1000

const mockTarget = (displayName, x, y, businessId) => ({
  key: displayName,
  objectId: `${businessId}-entity-id`,
  entityId: `${businessId}-cesium-guid`,
  businessId,
  id: businessId,
  objectType: 'reservoir',
  displayName,
  name: displayName,
  screenPosition: { x, y },
  data: {
    snapshot: { level: businessId === 'xuefeng' ? 912.98 : 616.4, inflow: businessId === 'xuefeng' ? 167 : 308, outflow: 146 },
    sourceLevel: 'reservoirCatalog',
  },
})

const xuefeng = mockTarget('薛峰水库', 100, 100, 'xuefeng')
const longtan = mockTarget('龙潭水库', 220, 100, 'longtan')
let targets = [xuefeng, longtan]

const resolver = new ReservoirTargetResolver({
  getTargets: () => targets,
  snapRadiusPx: GESTURE_INTERACTION_CONFIG.snapRadiusPx,
  releaseRadiusPx: GESTURE_INTERACTION_CONFIG.releaseRadiusPx,
  stableMs: GESTURE_INTERACTION_CONFIG.targetStableMs,
  smoothingMs: 0,
  now: () => now,
})

const multimodalContext = new MultimodalContextStore()

console.log('====================================================')
console.log('🧪 多模态主链端到端验收测试 (Case 1 ~ Case 6)')
console.log('====================================================\n')

// ----------------------------------------------------
// Case 1: 光标移动靠近水库 -> 自动吸附与 Preview
// ----------------------------------------------------
console.log('--- Case 1: 光标吸附水库与 Preview ---')
now = 2000
let snapResult = resolver.update({ x: 45, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(snapResult.state, RESERVOIR_TARGET_STATES.NEAR_TARGET, '距离 55px < 70px，先进入 NEAR_TARGET')
assert.equal(snapResult.hoverTarget.businessId, 'xuefeng')

now += GESTURE_INTERACTION_CONFIG.targetStableMs + 10
snapResult = resolver.update({ x: 45, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(snapResult.state, RESERVOIR_TARGET_STATES.SNAPPED, '稳定 200ms 后进入 SNAPPED 状态')
assert.equal(snapResult.snapped, true)
assert.equal(snapResult.hoverTarget.displayName, '薛峰水库')
assert.equal(snapResult.hoverTarget.data.snapshot.level, 912.98)
console.log('  ✓ Case 1 PASS: 光标靠近水库后稳定吸附，展示薛峰水库真实快照数据 (水位 912.98m, 入库 167m³/s)\n')

// ----------------------------------------------------
// Case 2: 握拳锁定 + 语音指代消歧 + 创建流量预测任务
// ----------------------------------------------------
console.log('--- Case 2: 握拳锁定 -> 语音指代消歧 -> 创建流量预测任务 ---')
const lockedTarget = resolver.lock()
assert.ok(lockedTarget, 'SNAPPED 状态下握拳成功锁定')
assert.equal(lockedTarget.businessId, 'xuefeng')
assert.equal(resolver.snapshot().state, RESERVOIR_TARGET_STATES.LOCKED)

multimodalContext.lockTarget(lockedTarget, 'fist')
assert.equal(multimodalContext.snapshot().target.name, '薛峰水库')
assert.equal(multimodalContext.snapshot().interaction.lockMethod, 'fist')

// 用户说：“预测一下这个水库未来的流量”
const userUtterance = '预测一下这个水库未来的流量'
const targetedQuery = multimodalContext.resolveVoice(userUtterance)

assert.equal(targetedQuery.intent, 'reservoir.forecast', '解析为流量预测意图')
assert.equal(targetedQuery.target.id, 'xuefeng', '“这个水库”成功消歧绑定为薛峰水库')
assert.equal(targetedQuery.target.name, '薛峰水库')
assert.equal(targetedQuery.parameters.horizon, null, '未提供具体时效时 horizon 为 null，不臆造')

// 创建 Forecast Task
const forecastTask = createForecastTaskForReservoir(targetedQuery.target, {
  initialQuery: userUtterance,
  horizonHours: 24,
})
assert.ok(forecastTask.rootTaskId.startsWith('task-forecast-xuefeng-'), '任务 ID 包含薛峰水库业务标识')
assert.equal(forecastTask.taskType, 'FORECAST')
assert.equal(forecastTask.title, '薛峰水库流量预测')
assert.equal(forecastTask.status, 'RUNNING')
assert.ok(forecastTask.nodes.length >= 8, '包含标准 8 节点预测 DAG')
assert.equal(forecastTask.nodes[0].action, 'intent.parse')
assert.equal(forecastTask.nodes[1].action, 'reservoir.getStatus')
assert.equal(forecastTask.nodes[2].action, 'cesium.selectObject')

multimodalContext.recordTaskCreated(forecastTask)
assert.equal(multimodalContext.snapshot().voice.createdTask.rootTaskId, forecastTask.rootTaskId)
console.log('  ✓ Case 2 PASS: 握拳锁定薛峰水库，“这个水库”消歧为薛峰水库，成功创建 Forecast Task 并记录上下文\n')

// ----------------------------------------------------
// Case 3: 未锁定水库时的错误边界处理
// ----------------------------------------------------
console.log('--- Case 3: 未锁定目标时的错误边界 ---')
multimodalContext.clearTarget()
assert.equal(multimodalContext.snapshot().target, null)

const noTargetQuery = multimodalContext.resolveVoice('预测一下这个水库未来的流量')
assert.equal(noTargetQuery.error, 'NO_TARGET_LOCKED', '无锁定目标时拒绝执行')
assert.equal(noTargetQuery.message, '请先指向并锁定目标水库。')
console.log('  ✓ Case 3 PASS: 无锁定目标时说“这个水库”，系统拒绝盲猜并明确提示“请先指向并锁定目标水库”\n')

// ----------------------------------------------------
// Case 4: 目标切换（薛峰水库 -> 龙潭水库）
// ----------------------------------------------------
console.log('--- Case 4: 目标切换（薛峰水库 -> 龙潭水库） ---')
// 1. 移至龙潭水库
now += 500
resolver.unlock()
resolver.update({ x: 220, y: 100, active: true, controlEnabled: true, timestamp: now })
now += GESTURE_INTERACTION_CONFIG.targetStableMs + 10
const snapLongtan = resolver.update({ x: 220, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(snapLongtan.state, RESERVOIR_TARGET_STATES.SNAPPED)
assert.equal(snapLongtan.hoverTarget.businessId, 'longtan')

// 2. 握拳锁定龙潭水库
const lockedLongtan = resolver.lock()
assert.equal(lockedLongtan.businessId, 'longtan')
multimodalContext.lockTarget(lockedLongtan, 'fist')

// 3. 语音提问预测
const longtanUtterance = '预测这个水库未来 12 小时的流量'
const longtanQuery = multimodalContext.resolveVoice(longtanUtterance)
assert.equal(longtanQuery.intent, 'reservoir.forecast')
assert.equal(longtanQuery.target.id, 'longtan')
assert.equal(longtanQuery.target.name, '龙潭水库')
assert.equal(longtanQuery.parameters.horizon, 12, '正确提取 12 小时预测时效')

const longtanTask = createForecastTaskForReservoir(longtanQuery.target, {
  initialQuery: longtanUtterance,
  horizon: longtanQuery.parameters.horizon,
})
assert.ok(longtanTask.rootTaskId.startsWith('task-forecast-longtan-'))
assert.equal(longtanTask.title, '龙潭水库流量预测')
console.log('  ✓ Case 4 PASS: 切换到龙潭水库后握拳锁定，成功为龙潭水库创建 12h 流量预测 Task\n')

// ----------------------------------------------------
// Case 5: 误握拳测试（空白区域误握拳不锁目标）
// ----------------------------------------------------
console.log('--- Case 5: 误握拳测试（空白区域） ---')
resolver.unlock()
now += 100
const freeState = resolver.update({ x: 800, y: 800, active: true, controlEnabled: true, timestamp: now })
assert.equal(freeState.state, RESERVOIR_TARGET_STATES.FREE, '空白区域处于 FREE 状态')

const falseLock = resolver.lock()
assert.equal(falseLock, null, 'FREE 状态下握拳不返回任何锁定目标')
assert.equal(resolver.snapshot().state, RESERVOIR_TARGET_STATES.FREE, '状态保持为 FREE')
assert.equal(resolver.snapshot().selectedTarget, null, 'selectedTarget 保持为 null')
console.log('  ✓ Case 5 PASS: 空白区域误握拳不会锁定任何水库，状态稳固保持 FREE\n')

// ----------------------------------------------------
// Case 6: 锁定保持测试（手移开依然保持选中）
// ----------------------------------------------------
console.log('--- Case 6: 锁定保持测试（光标移开后保持锁定） ---')
now += 100
resolver.update({ x: 100, y: 100, active: true, controlEnabled: true, timestamp: now })
now += GESTURE_INTERACTION_CONFIG.targetStableMs + 10
resolver.update({ x: 100, y: 100, active: true, controlEnabled: true, timestamp: now })
const lockedXuefengAgain = resolver.lock()
assert.equal(lockedXuefengAgain.businessId, 'xuefeng')

// 光标大幅移出至 (950, 950)
now += 100
const moveAwayResult = resolver.update({ x: 950, y: 950, active: true, controlEnabled: true, timestamp: now })
assert.equal(moveAwayResult.state, RESERVOIR_TARGET_STATES.LOCKED, '即使光标移走，状态依然保持 LOCKED')
assert.equal(moveAwayResult.selectedTarget.businessId, 'xuefeng', 'selectedTarget 稳固保持为薛峰水库')

// 语音解除锁定
const unlockVoice = multimodalContext.resolveVoice('取消锁定')
assert.equal(unlockVoice.intent, INTENT_TYPES.UNLOCK)
assert.equal(multimodalContext.snapshot().target, null)
console.log('  ✓ Case 6 PASS: 锁定后光标离开目标区域，selectedTarget 稳固保持；语音“取消锁定”后成功释放\n')

console.log('====================================================')
console.log('🎉 所有 6 大测试用例全部 PASS！多模态主链闭环完成！')
console.log('====================================================\n')
