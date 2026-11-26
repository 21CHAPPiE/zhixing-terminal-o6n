/**
 * Pure port of src/hydro_pet/animation.py + tracking.py (TargetSelector, MotionSmoother,
 * BlinkAnimator) to JS. Kept behaviourally identical to the tested Python originals so the
 * ported test cases in tests/test_hydro_pet_kinematics.mjs can assert the same fixtures as
 * tests/test_hydro_pet_logic.py. LipSync and HandSnapshotAdapter are intentionally omitted —
 * this phase only drives IDLE/TRACKING/OFFLINE, and hand position here comes pre-normalized
 * from the device/rock5a/gesture WS payload (screen_x/screen_y), not raw landmarks.
 */

function clamp(value, low, high) {
  return Math.max(low, Math.min(high, value))
}

export class SpringAxis {
  constructor(responseS, maxSpeed = 8.0, maxAcceleration = 80.0) {
    this.responseS = responseS
    this.maxSpeed = maxSpeed
    this.maxAcceleration = maxAcceleration
    this.value = 0.0
    this.velocity = 0.0
  }

  step(target, dt) {
    dt = clamp(dt, 0.0, 0.1)
    if (dt <= 0.0) return this.value
    const omega = 4.6 / Math.max(this.responseS, 0.02)
    let acceleration = omega * omega * (target - this.value) - 2.0 * omega * this.velocity
    acceleration = clamp(acceleration, -this.maxAcceleration, this.maxAcceleration)
    this.velocity = clamp(this.velocity + acceleration * dt, -this.maxSpeed, this.maxSpeed)
    this.value = clamp(this.value + this.velocity * dt, -1.0, 1.0)
    return this.value
  }
}

export class MotionSmoother {
  constructor(gazeResponseS, headResponseS, deadZone) {
    this.x = new SpringAxis(gazeResponseS)
    this.y = new SpringAxis(gazeResponseS)
    this.tilt = new SpringAxis(headResponseS, 30.0, 200.0)
    this.deadZone = deadZone
    this._lastTime = null
  }

  step(target, tilt, now) {
    const dt = this._lastTime === null ? 0.0 : now - this._lastTime
    this._lastTime = this._lastTime === null ? now : Math.max(now, this._lastTime)
    const shape = (v) => {
      if (Math.abs(v) < this.deadZone) return 0.0
      const scaled = (Math.abs(v) - this.deadZone) / (1.0 - this.deadZone)
      return Math.sign(v) * scaled
    }
    let tx = shape(target[0])
    let ty = shape(target[1])
    tx = Math.sign(tx) * Math.abs(tx) ** 1.25
    ty = Math.sign(ty) * Math.abs(ty) ** 1.25
    return [this.x.step(tx, dt), this.y.step(ty, dt), this.tilt.step(tilt / 6.0, dt) * 6.0]
  }
}

/** Deterministic PRNG (mulberry32) so blink timing is testable without Math.random. */
export function mulberry32(seed) {
  let a = seed >>> 0
  return function rng() {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export class BlinkAnimator {
  constructor({ rng, now = 0.0 } = {}) {
    this.rng = rng || Math.random
    this._next = now + this._uniform(3.0, 7.0)
    this._started = null
  }

  _uniform(low, high) {
    return low + this.rng() * (high - low)
  }

  step(now, speaking = false, sleep = false) {
    if (sleep) return 1.0
    if (this._started === null && now >= this._next) this._started = now
    if (this._started === null) return 0.0
    const phase = (now - this._started) / 0.16
    if (phase >= 1.0) {
      this._started = null
      this._next = now + this._uniform(speaking ? 4.0 : 3.0, speaking ? 8.0 : 7.0)
      return 0.0
    }
    return clamp(1.0 - Math.abs(phase * 2.0 - 1.0), 0.0, 1.0)
  }
}

/**
 * hand: { trackId, timestamp, center: [x, y] } — x/y already normalized 0..1
 * (matches device/rock5a/gesture's screen_x/screen_y, not raw landmarks).
 */
export class TargetSelector {
  constructor({ graceS = 0.25, returnS = 0.8, maxTiltDegrees = 6.0, enableTwoHandTilt = false } = {}) {
    this.graceS = graceS
    this.returnS = returnS
    this.maxTiltDegrees = maxTiltDegrees
    this.enableTwoHandTilt = enableTwoHandTilt
    this._activeId = null
    this._lastSeen = -Infinity
    this._lastTarget = [0.0, 0.0]
    this._returnStarted = null
  }

  update(hands, now) {
    const visible = new Map(hands.map((h) => [h.trackId, h]))
    let chosen = []
    if (visible.size >= 2) {
      const ids = Array.from(visible.keys()).sort((a, b) => a - b).slice(0, 2)
      chosen = ids.map((id) => visible.get(id))
      this._activeId = chosen[0].trackId
    } else if (visible.size) {
      if (visible.has(this._activeId)) {
        chosen = [visible.get(this._activeId)]
      } else if (this._activeId !== null && now - this._lastSeen <= this.graceS) {
        return { timestamp: now, normalized: this._lastTarget, trackIds: [this._activeId], headTiltDegrees: 0.0, inGrace: true }
      } else {
        const minId = Math.min(...visible.keys())
        chosen = [visible.get(minId)]
        this._activeId = minId
      }
    }

    if (chosen.length) {
      this._lastSeen = now
      this._returnStarted = null
      const x = chosen.reduce((sum, h) => sum + h.center[0], 0) / chosen.length
      const y = chosen.reduce((sum, h) => sum + h.center[1], 0) / chosen.length
      this._lastTarget = [x * 2.0 - 1.0, y * 2.0 - 1.0]
      let tilt = 0.0
      if (chosen.length === 2 && this.enableTwoHandTilt) {
        const line = [...chosen].sort((a, b) => a.center[0] - b.center[0])
        const dx = line[1].center[0] - line[0].center[0]
        const dy = line[1].center[1] - line[0].center[1]
        tilt = clamp((Math.atan2(dy, dx) * 180) / Math.PI, -this.maxTiltDegrees, this.maxTiltDegrees)
      }
      return {
        timestamp: now,
        normalized: this._lastTarget,
        trackIds: chosen.map((h) => h.trackId),
        headTiltDegrees: tilt,
        inGrace: false,
      }
    }

    const lostFor = now - this._lastSeen
    if (lostFor <= this.graceS) {
      return {
        timestamp: now,
        normalized: this._lastTarget,
        trackIds: this._activeId === null ? [] : [this._activeId],
        headTiltDegrees: 0.0,
        inGrace: true,
      }
    }
    if (this._returnStarted === null) this._returnStarted = this._lastSeen + this.graceS
    const progress = clamp((now - this._returnStarted) / Math.max(this.returnS, 1e-6), 0.0, 1.0)
    const eased = 1.0 - (1.0 - progress) ** 3
    const target = [this._lastTarget[0] * (1.0 - eased), this._lastTarget[1] * (1.0 - eased)]
    if (progress >= 1.0) {
      this._lastTarget = [0.0, 0.0]
      this._activeId = null
    }
    return { timestamp: now, normalized: target, trackIds: [], headTiltDegrees: 0.0, inGrace: false }
  }
}
