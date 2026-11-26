// Ports the fixtures from tests/test_hydro_pet_logic.py (TargetSelector/MotionSmoother/
// BlinkAnimator) against the JS port in src/services/hydroPetKinematics.js, so the two
// implementations are checked against the same behavioural contract. BlinkAnimator's timing
// test uses a fixed rng (not Python's random.Random(1)) — a different PRNG algorithm cannot
// reproduce CPython's Mersenne Twister sequence bit-for-bit, and pretending otherwise would be
// a fake pass, not a real one. The test instead asserts the same shape (pre-blink zero,
// mid-blink peak, stall-safe reset, sleep override), which is the actual contract that matters.

import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../src/services/hydroPetKinematics.js', import.meta.url), 'utf8')
const { TargetSelector, MotionSmoother, BlinkAnimator } = await import(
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

function hand(trackId, x, y, timestamp = 1.0) {
  return { trackId, timestamp, center: [x, y] }
}

function approx(actual, expected, epsilon = 1e-6) {
  assert.ok(Math.abs(actual - expected) <= epsilon, `expected ${actual} within ${epsilon} of ${expected}`)
}

await test('zero hand grace then smooth center return', () => {
  const selector = new TargetSelector({ graceS: 0.25, returnS: 0.8 })
  const first = selector.update([hand(7, 0.9, 0.2)], 1.0)
  approx(first.normalized[0], 0.8)
  approx(first.normalized[1], -0.6)

  const grace = selector.update([], 1.2)
  assert.equal(grace.inGrace, true)
  approx(grace.normalized[0], 0.8)
  approx(grace.normalized[1], -0.6)

  const halfway = selector.update([], 1.65)
  assert.ok(halfway.normalized[0] > 0.0 && halfway.normalized[0] < 0.8)

  const settled = selector.update([], 2.6)
  approx(settled.normalized[0], 0.0)
  approx(settled.normalized[1], 0.0)
})

await test('one hand retains stable track and does not swap during grace', () => {
  const selector = new TargetSelector({ graceS: 0.25 })
  selector.update([hand(3, 0.2, 0.5)], 1.0)
  const result = selector.update([hand(9, 0.8, 0.5)], 1.1)
  assert.equal(result.inGrace, true)
  assert.deepEqual(result.trackIds, [3])

  const acquired = selector.update([hand(9, 0.8, 0.5)], 1.4)
  assert.deepEqual(acquired.trackIds, [9])
})

await test('two hand midpoint and tilt clamp', () => {
  const selector = new TargetSelector({ enableTwoHandTilt: true, maxTiltDegrees: 5 })
  const result = selector.update([hand(2, 0.8, 0.9), hand(1, 0.2, 0.1)], 2.0)
  approx(result.normalized[0], 0.0)
  approx(result.normalized[1], 0.0)
  assert.ok(Math.abs(result.headTiltDegrees) <= 5)
  assert.deepEqual(result.trackIds, [1, 2])
})

await test('timestamp aware smoothing is bounded and handles a timing stall', () => {
  const smoother = new MotionSmoother(0.14, 0.24, 0.02)
  smoother.step([1, -1], 6, 1.0)
  const [x, y, tilt] = smoother.step([1, -1], 6, 10.0)
  assert.ok(x >= -1 && x <= 1)
  assert.ok(y >= -1 && y <= 1)
  assert.ok(tilt >= -6 && tilt <= 6)
})

await test('blink shape: pre-blink zero, mid-blink peak, stall-safe reset, sleep override', () => {
  const rng = () => 0 // makes _uniform(low, high) deterministically return `low`
  const blink = new BlinkAnimator({ rng, now: 0.0 }) // _next = 0 + uniform(3, 7) = 3.0

  assert.equal(blink.step(2.9), 0.0) // before the scheduled blink
  assert.equal(blink.step(3.0), 0.0) // latches _started at exactly the scheduled time
  assert.ok(blink.step(3.08) > 0.9) // mid-blink (phase 0.5 of the 0.16s window) is near-closed
  assert.equal(blink.step(3.2), 0.0) // frame skipped past blink end -> resolves closed, not stuck
  assert.equal(blink.step(999, false, true), 1.0) // sleep forces fully-closed regardless of phase
})

console.log(`\n${passed} passed, ${failed} failed, ${passed + failed} total`)
if (failed) process.exit(1)
