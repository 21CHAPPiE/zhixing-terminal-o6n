import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../src/components/competition/taskAdapterRegistry.js', import.meta.url), 'utf8')
const { createTaskAdapterRegistry, calculateTaskProgress, calculateRiskNodeCount } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)

const registry = createTaskAdapterRegistry({ initialQuery: '演示任务请求' })
const tasks = registry.listTasks()
assert.match(tasks[0].rootTaskId, /^task-forecast-xuefeng-[a-z0-9]+$/)
assert.deepEqual(tasks.slice(1).map(task => task.rootTaskId), [
  'task-emergency-longmen-001', 'task-gate-g05-001',
])
// Current forecasts begin with validated input and await Runtime, rather than
// inventing a failed model call. Inject an explicit failure fixture to exercise
// the correction/demo adapter below; this is not a live forecast acceptance.
const forecastAdapter = registry.adapterFor('forecast-xuefeng')
assert.equal(forecastAdapter.task.nodes.find(node => node.nodeId === 'fc-04').status, 'COMPLETED')
forecastAdapter.task.nodes.find(node => node.nodeId === 'fc-04').status = 'FAILED'
forecastAdapter.task.status = 'FAILED'
forecastAdapter.task.nodes.find(node => node.nodeId === 'fc-05').status = 'PENDING'

let forecast = registry.loadTask('forecast-xuefeng')
assert.equal(forecast.status, 'FAILED')
assert.equal(forecast.nodes.find(node => node.nodeId === 'fc-04').status, 'FAILED')
assert.equal(calculateRiskNodeCount(forecast), 0)
assert.equal(calculateTaskProgress(forecast).completed, 3)
registry.correctTask('forecast-xuefeng', { reason: '补齐输入窗口' })
forecast = registry.loadTask('forecast-xuefeng')
assert.equal(forecast.revision, 2)
assert.equal(forecast.status, 'QUEUED')
await registry.runTask('forecast-xuefeng')
forecast = registry.loadTask('forecast-xuefeng')
assert.equal(forecast.status, 'COMPLETED')
assert.equal(calculateTaskProgress(forecast).completed, 8)
assert.ok(registry.loadEvidence('forecast-xuefeng').some(item => item.id === 'EV-FCAST-CORRECTION-002'))

let emergency = registry.loadTask('emergency-longmen')
assert.equal(emergency.status, 'WAIT_CONFIRM')
assert.equal(emergency.nodes.find(node => node.status === 'WAIT_CONFIRM').requireConfirmation, true)
await registry.confirmTask('emergency-longmen', '值班长')
emergency = registry.loadTask('emergency-longmen')
assert.equal(emergency.status, 'COMPLETED')
assert.ok(registry.loadEvidence('emergency-longmen').some(item => item.category === '人工确认'))

let gate = registry.loadTask('gate-g05')
assert.equal(calculateRiskNodeCount(gate), 3)
await assert.rejects(() => registry.runTask('gate-g05'), /高风险控制|人工确认/)
await registry.confirmTask('gate-g05', '值班长')
gate = registry.loadTask('gate-g05')
assert.equal(gate.status, 'COMPLETED')
assert.equal(gate.nodes.find(node => node.nodeId === 'gate-05').result.summary.includes('Demo Control'), true)
assert.throws(() => registry.undoTask('emergency-longmen'), /不可撤销/)
assert.doesNotThrow(() => registry.undoTask('gate-g05'))
assert.equal(registry.loadTask('gate-g05').revision, 2)

const cancellable = createTaskAdapterRegistry().loadTask('emergency-longmen')
assert.equal(cancellable.status, 'WAIT_CONFIRM')
const cancelledRegistry = createTaskAdapterRegistry()
cancelledRegistry.cancelTask('emergency-longmen', '测试取消')
assert.equal(cancelledRegistry.loadTask('emergency-longmen').status, 'CANCELLED')
console.log('PASS task execution registry: switching, status, confirmation, correction, revision, evidence, demo control, undo')
