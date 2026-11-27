import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../src/services/gesturePointerBinding.js', import.meta.url), 'utf8')
const { GesturePointerBinding } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
)

let passed = 0
let failed = 0

async function test(name, fn) {
  try {
    await fn()
    passed += 1
    console.log(`  ✓ ${name}`)
  } catch (error) {
    failed += 1
    console.log(`  ✗ ${name}`)
    console.log(`    ${error.stack || error.message}`)
  }
}

function harness(pick) {
  let now = 1_800_000_000_000
  let timerCallback = null
  const reports = []
  let pickCalls = 0
  const binding = new GesturePointerBinding({
    assistant: { updatePointerTarget: payload => reports.push(payload) },
    getScene: () => ({
      assistantPickPointerTarget(x, y) {
        pickCalls += 1
        return pick(x, y)
      },
    }),
    now: () => now,
    setTimer: callback => { timerCallback = callback; return 1 },
    clearTimer: () => { timerCallback = null },
  })
  return {
    binding,
    reports,
    get pickCalls() { return pickCalls },
    advance(ms) { now += ms },
    fireTimer() { if (timerCallback) timerCallback() },
    now: () => now,
  }
}

const frame = {
  x: 640,
  y: 360,
  confidence: 0.92,
  timestamp: 1_800_000_000_000,
  pointerActive: true,
  controlEnabled: true,
}

console.log('\nGesture pointer business binding:')

await test('raw screen coordinates are never promoted to a business object', () => {
  const state = harness(() => null)
  state.binding.handleFrame(frame)
  assert.equal(state.reports.length, 1)
  assert.equal(state.reports[0].objectId, '')
  assert.notEqual(state.reports[0].objectId, String(frame.x))
})

await test('Cesium hit reports the dynamic business object id', () => {
  const state = harness(() => ({
    objectId: 'reservoir-from-live-entity-73',
    objectType: 'reservoir',
    displayName: '实时实体 73',
  }))
  state.binding.handleFrame(frame)
  assert.equal(state.reports[0].objectId, 'reservoir-from-live-entity-73')
  assert.equal(state.reports[0].screenX, 640)
  assert.equal(state.reports[0].confidence, 0.92)
})

await test('a miss after a hit clears the previous pointer target', () => {
  let hit = true
  const state = harness(() => hit
    ? { objectId: 'region-live-9', objectType: 'region', displayName: '实时区域 9' }
    : null)
  state.binding.handleFrame(frame)
  hit = false
  // 拾取有节流：光标不动时最多沿用上次结果 500 ms，之后重新拾取发现未命中
  state.advance(520)
  state.binding.handleFrame({ ...frame, timestamp: state.now() })
  assert.equal(state.reports.length, 2)
  assert.equal(state.reports[1].objectId, '')
})

await test('low-confidence frames are rejected before Cesium pick', () => {
  const state = harness(() => ({ objectId: 'must-not-run', objectType: 'reservoir', displayName: 'x' }))
  state.binding.handleFrame({ ...frame, confidence: 0.49 })
  assert.equal(state.pickCalls, 0)
  assert.equal(state.reports[0].objectId, '')
})

await test('stale targets expire and publish a clear update', () => {
  const state = harness(() => ({ objectId: 'reservoir-live-2', objectType: 'reservoir', displayName: '实时水库 2' }))
  state.binding.handleFrame(frame)
  state.advance(1501)
  state.fireTimer()
  assert.equal(state.reports.at(-1).objectId, '')
})

await test('continuous frames for one object are deduplicated but periodically refreshed', () => {
  const state = harness(() => ({ objectId: 'reservoir-live-5', objectType: 'reservoir', displayName: '实时水库 5' }))
  state.binding.handleFrame(frame)
  state.advance(100)
  state.binding.handleFrame({ ...frame, timestamp: state.now() })
  assert.equal(state.reports.length, 1)
  state.advance(700)
  state.binding.handleFrame({ ...frame, timestamp: state.now() })
  assert.equal(state.reports.length, 2)
  assert.equal(state.reports[1].objectId, 'reservoir-live-5')
})

await test('route changes can force-clear an unchanged target', () => {
  const state = harness(() => ({ objectId: 'region-live-4', objectType: 'region', displayName: '实时区域 4' }))
  state.binding.handleFrame(frame)
  state.binding.clear('route_changed', true)
  assert.equal(state.reports.at(-1).objectId, '')
})

await test('Cesium picks are throttled to at most 10 per second while the cursor moves', () => {
  const state = harness(() => null)
  for (let i = 0; i < 30; i += 1) {            // 30 Hz for one second, moving 20 px per frame
    state.binding.handleFrame({ ...frame, x: 100 + i * 20, timestamp: state.now() })
    state.advance(33)
  }
  assert.ok(state.pickCalls <= 10, `picks=${state.pickCalls}`)
  // 33 ms frames: the first frame >= 100 ms after a pick is the 4th one, so ~8 picks/s
  assert.ok(state.pickCalls >= 7, `picks=${state.pickCalls}`)
})

await test('a still cursor (< 4 px) reuses the last pick for up to 500 ms', () => {
  const state = harness(() => ({ objectId: 'region-live-1', objectType: 'region', displayName: '实时区域 1' }))
  state.binding.handleFrame(frame)
  for (let i = 0; i < 12; i += 1) {             // ~400 ms of 3 px jitter
    state.advance(33)
    state.binding.handleFrame({ ...frame, x: frame.x + (i % 2 ? 3 : -3), timestamp: state.now() })
  }
  assert.equal(state.pickCalls, 1)
  state.advance(120)                            // now > 500 ms old -> re-pick even without movement
  state.binding.handleFrame({ ...frame, timestamp: state.now() })
  assert.equal(state.pickCalls, 2)
  assert.equal(state.reports.at(-1).objectId, 'region-live-1')
})

await test('moving at least 4 px re-picks once the 100 ms interval has passed', () => {
  const state = harness(() => null)
  state.binding.handleFrame(frame)
  state.advance(50)
  state.binding.handleFrame({ ...frame, x: frame.x + 40, timestamp: state.now() })
  assert.equal(state.pickCalls, 1, 'within 100 ms the cached result is reused')
  state.advance(60)
  state.binding.handleFrame({ ...frame, x: frame.x + 44, timestamp: state.now() })
  assert.equal(state.pickCalls, 2)
})

await test('a snapped reservoir target never triggers a Cesium pick', () => {
  const state = harness(() => { throw new Error('must not pick') })
  const resolvedTarget = { objectId: 'h8', objectType: 'reservoir', displayName: '薛峰水库' }
  for (let i = 0; i < 10; i += 1) {
    state.binding.handleFrame({ ...frame, x: 100 + i * 30, resolvedTarget, timestamp: state.now() })
    state.advance(33)
  }
  assert.equal(state.pickCalls, 0)
  assert.equal(state.reports[0].objectId, 'h8')
})

await test('losing the pointer drops the pick cache so the next frame picks fresh', () => {
  const state = harness(() => null)
  state.binding.handleFrame(frame)
  state.binding.handleFrame({ ...frame, pointerActive: false })
  state.advance(10)
  state.binding.handleFrame({ ...frame, timestamp: state.now() })
  assert.equal(state.pickCalls, 2)
})

const sceneSource = await readFile(new URL('../src/components/CesiumScene.vue', import.meta.url), 'utf8')
await test('formal Cesium target resolution uses drillPick or pick and no fixed business id', () => {
  assert.match(sceneSource, /assistantPickPointerTarget\(screenX, screenY\)/)
  assert.match(sceneSource, /scene\.drillPick/)
  assert.match(sceneSource, /scene\.pick/)
  assert.doesNotMatch(sceneSource, /assistantPickPointerTarget[\s\S]{0,1500}reservoir-guxian/)
})

await test('pick first, then a shallow drillPick (depth 4) only when something was hit', () => {
  const start = sceneSource.indexOf('    assistantPickPointerTarget(')
  const body = sceneSource.slice(start, start + 2000)
  assert.match(sceneSource, /const POINTER_DRILL_DEPTH = 4/)
  assert.doesNotMatch(body, /drillPick\(position, 10\)/)
  assert.match(body, /const top = viewer\.scene\.pick\(position\)/)
  assert.match(body, /if \(picks\.length && typeof viewer\.scene\.drillPick === 'function'\)/)
  assert.match(body, /drillPick\(position, POINTER_DRILL_DEPTH\)/)
  assert.match(body, /recordPick\(performance\.now\(\) - started, pickKind\)/)
})

console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`)
if (failed) process.exit(1)
