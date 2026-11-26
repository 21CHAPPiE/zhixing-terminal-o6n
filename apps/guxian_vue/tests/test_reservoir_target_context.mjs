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

const { ReservoirTargetResolver, RESERVOIR_TARGET_STATES } = await importSource('../src/services/reservoirTargetResolver.js')
const { MultimodalContextStore } = await importSource('../src/services/multimodalContext.js')

let now = 1000
const target = (key, x, y, id = key) => ({
  key,
  objectId: `${key}-entity`,
  businessId: id,
  id: id,
  objectType: 'reservoir',
  displayName: key,
  screenPosition: { x, y },
  data: { snapshot: { level: 10, inflow: 2 }, sourceLevel: 'demo_estimated' },
})

let targets = [target('薛峰水库', 100, 100, 'xuefeng')]
const resolver = new ReservoirTargetResolver({
  getTargets: () => targets,
  snapRadiusPx: 70,
  releaseRadiusPx: 100,
  stableMs: 180,
  smoothingMs: 0,
  now: () => now,
})

console.log('\nReservoir target resolver and multimodal context:')

let result = resolver.update({ x: 40, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(result.state, RESERVOIR_TARGET_STATES.NEAR_TARGET)
assert.equal(result.hoverTarget.displayName, '薛峰水库')
now += 181
result = resolver.update({ x: 40, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(result.state, RESERVOIR_TARGET_STATES.SNAPPED)
assert.equal(result.snapped, true)

now += 10
resolver.update({ x: 195, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(resolver.snapshot().snapped, true, 'release hysteresis keeps target inside release radius')
now += 10
result = resolver.update({ x: 205, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(result.state, RESERVOIR_TARGET_STATES.FREE)

targets = [target('薛峰水库', 100, 100, 'xuefeng'), target('龙潭水库', 220, 100, 'longtan')]
now += 10
resolver.update({ x: 100, y: 100, active: true, controlEnabled: true, timestamp: now })
now += 181
resolver.update({ x: 100, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(resolver.lock().businessId, 'xuefeng')
now += 10
resolver.update({ x: 220, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(resolver.snapshot().selectedTarget.businessId, 'xuefeng')
assert.equal(resolver.snapshot().state, RESERVOIR_TARGET_STATES.LOCKED)
now += 181
resolver.update({ x: 220, y: 100, active: true, controlEnabled: true, timestamp: now })
assert.equal(resolver.snapshot().hoverTarget.businessId, 'longtan')
assert.equal(resolver.unlock().businessId, 'xuefeng')
assert.equal(resolver.lock().businessId, 'longtan')

const store = new MultimodalContextStore()
store.lockTarget(target('薛峰水库', 100, 100, 'xuefeng'))
const query = store.resolveVoice('这个水库现在有什么问题？')
assert.equal(query.intent, 'reservoir.query')
assert.equal(query.target.id, 'xuefeng')
assert.deepEqual(query.structuredStatus, {})
assert.match(query.prompt, /薛峰水库/)
assert.match(query.prompt, /这个水库现在有什么问题/)
assert.match(query.prompt, /不得虚构实时异常/)

console.log('  ✓ snap dwell and release hysteresis')
console.log('  ✓ selected target survives hover movement and can unlock')
console.log('  ✓ voice query inherits the locked reservoir context')
console.log('\n3 passed, 0 failed, 3 total')
