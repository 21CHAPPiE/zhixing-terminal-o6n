import fs from 'fs'
import path from 'path'
import assert from 'assert/strict'

const FIXTURES_DIR = path.resolve('tests/protocol-fixtures')

console.log('====================================================')
console.log('🧪 JS ↔ Java ↔ Python 统一协议一致性交叉校验')
console.log('====================================================\n')

// 1. 校验 action-invoke.json
console.log('--- 1. action-invoke.json 校验 ---')
const invokeRaw = fs.readFileSync(path.join(FIXTURES_DIR, 'action-invoke.json'), 'utf8')
const invokeData = JSON.parse(invokeRaw)

assert.equal(invokeData.version, '1.0.0', 'version 必须为 1.0.0')
assert.equal(invokeData.type, 'action.invoke', 'type 为 action.invoke')
assert.equal(invokeData.payload.actionName, 'reservoir.getStatus')
assert.equal(invokeData.payload.arguments.reservoirId, 'xuefeng')
assert.equal(invokeData.idempotencyKey, 'idem-fixture-999')
console.log('  ✓ PASS: JS 端成功解析标准 action.invoke 协议信封\n')

// 2. 校验 action-result.json
console.log('--- 2. action-result.json 校验 ---')
const resultRaw = fs.readFileSync(path.join(FIXTURES_DIR, 'action-result.json'), 'utf8')
const resultData = JSON.parse(resultRaw)

assert.equal(resultData.version, '1.0.0')
assert.equal(resultData.type, 'action.result')
assert.equal(resultData.payload.actionName, 'reservoir.getStatus')
assert.equal(resultData.payload.success, true)
assert.equal(resultData.payload.output.waterLevel, 912.98)
assert.equal(resultData.payload.metadata.executorType, 'JAVA_SDK')
console.log('  ✓ PASS: JS 端成功解析标准 action.result (JAVA_SDK) 执行产物\n')

// 3. 校验 context-update.json
console.log('--- 3. context-update.json 校验 ---')
const contextRaw = fs.readFileSync(path.join(FIXTURES_DIR, 'context-update.json'), 'utf8')
const contextData = JSON.parse(contextRaw)

assert.equal(contextData.version, '1.0.0')
assert.equal(contextData.type, 'context.update')
assert.equal(contextData.payload.service, 'guxian-reservoir-service')
assert.deepEqual(contextData.payload.availableActions, ['reservoir.getStatus', 'reservoir.getCharacteristicLevels'])
console.log('  ✓ PASS: JS 端成功解析 Java SDK 上报的业务上下文与 Action Catalog\n')

console.log('====================================================')
console.log('🎉 跨语言协议一致性测试全部 PASS！')
console.log('====================================================\n')
