export const POINTER_TARGET_MIN_CONFIDENCE = 0.5
export const POINTER_TARGET_TTL_MS = 1500
export const POINTER_TARGET_REFRESH_MS = 750
// Cesium 拾取要重绘拾取缓冲区，原来每个手势帧（约 30 Hz）都拾取一次。现在：
// 两次拾取至少间隔 100 ms（每秒最多 10 次）；光标移动不到 4 px 时沿用上次结果，
// 但最多沿用 500 ms（相机飞行/图层变化后仍能及时更新）。
export const POINTER_PICK_INTERVAL_MS = 100
export const POINTER_PICK_MIN_MOVE_PX = 4
export const POINTER_PICK_MAX_AGE_MS = 500

function normalizeTimestamp(value, fallback) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback
  return parsed < 10000000000 ? Math.round(parsed * 1000) : Math.round(parsed)
}

function validTarget(target) {
  return Boolean(
    target
    && typeof target.objectId === 'string' && target.objectId
    && ['reservoir', 'region'].includes(target.objectType)
    && typeof target.displayName === 'string' && target.displayName
  )
}

export class GesturePointerBinding {
  constructor({
    assistant,
    getScene,
    minConfidence = POINTER_TARGET_MIN_CONFIDENCE,
    ttlMs = POINTER_TARGET_TTL_MS,
    refreshMs = POINTER_TARGET_REFRESH_MS,
    pickIntervalMs = POINTER_PICK_INTERVAL_MS,
    pickMinMovePx = POINTER_PICK_MIN_MOVE_PX,
    pickMaxAgeMs = POINTER_PICK_MAX_AGE_MS,
    now = () => Date.now(),
    setTimer = (callback, delay) => setTimeout(callback, delay),
    clearTimer = timer => clearTimeout(timer),
  }) {
    this.assistant = assistant
    this.getScene = getScene
    this.minConfidence = minConfidence
    this.ttlMs = ttlMs
    this.refreshMs = refreshMs
    this.pickIntervalMs = pickIntervalMs
    this.pickMinMovePx = pickMinMovePx
    this.pickMaxAgeMs = pickMaxAgeMs
    this.lastPick = null  // { x, y, at, target }
    this.now = now
    this.setTimer = setTimer
    this.clearTimer = clearTimer
    this.lastTargetKey = ''
    this.lastReportedAt = 0
    this.lastSeenAt = 0
    this.lastScreen = { x: 0, y: 0 }
    this.hasPublished = false
    this.expiryTimer = null
  }

  handleFrame(frame = {}) {
    const now = this.now()
    const screenX = Number(frame.x)
    const screenY = Number(frame.y)
    const confidence = Number(frame.confidence)
    const timestamp = normalizeTimestamp(frame.timestamp, now)
    this.lastScreen = {
      x: Number.isFinite(screenX) ? screenX : 0,
      y: Number.isFinite(screenY) ? screenY : 0,
    }

    if (frame.controlEnabled === false || frame.pointerActive === false) {
      return this.clear('pointer_inactive', false, timestamp)
    }
    if (!Number.isFinite(screenX) || !Number.isFinite(screenY)) {
      return this.clear('screen_coordinate_invalid', false, timestamp)
    }
    if (!Number.isFinite(confidence) || confidence < this.minConfidence) {
      return this.clear('low_confidence', false, timestamp)
    }
    if (now - timestamp > this.ttlMs) {
      return this.clear('stale_frame', false, timestamp)
    }

    const scene = this.getScene && this.getScene()
    if (!scene || typeof scene.assistantPickPointerTarget !== 'function') {
      return this.clear('scene_not_ready', false, timestamp)
    }

    let target = validTarget(frame.resolvedTarget) ? frame.resolvedTarget : null
    if (!target) target = this._throttledPick(scene, screenX, screenY, now)
    if (!validTarget(target)) return this.clear('no_business_target', false, timestamp)

    this.lastSeenAt = now
    this._armExpiry()
    const key = `${target.objectType}:${target.objectId}`
    if (this.lastTargetKey === key && now - this.lastReportedAt < this.refreshMs) {
      return { status: 'deduplicated', target }
    }

    this._publish({
      objectId: target.objectId,
      objectType: target.objectType,
      displayName: target.displayName,
      screenX,
      screenY,
      confidence,
      timestamp,
      ...(Array.isArray(target.candidates) ? { candidates: target.candidates } : {}),
    })
    this.lastTargetKey = key
    this.lastReportedAt = now
    return { status: 'reported', target }
  }

  _throttledPick(scene, screenX, screenY, now) {
    const cached = this.lastPick
    if (cached) {
      const age = now - cached.at
      const moved = Math.hypot(screenX - cached.x, screenY - cached.y)
      if (age < this.pickIntervalMs) return cached.target
      if (moved < this.pickMinMovePx && age < this.pickMaxAgeMs) return cached.target
    }
    let target = null
    try {
      target = scene.assistantPickPointerTarget(screenX, screenY)
    } catch (_) {
      target = null
    }
    this.lastPick = { x: screenX, y: screenY, at: now, target }
    return target
  }

  clear(reason = 'cleared', force = false, timestamp = this.now()) {
    // 拾取未命中时保留缓存（避免每帧重拾）；其他原因清空，下一帧重新拾取
    if (reason !== 'no_business_target') this.lastPick = null
    this._cancelExpiry()
    const shouldPublish = force || !this.hasPublished || Boolean(this.lastTargetKey)
    this.lastTargetKey = ''
    this.lastSeenAt = 0
    if (!shouldPublish) return { status: 'deduplicated-clear', reason }
    this._publish({
      objectId: '',
      objectType: '',
      displayName: '',
      screenX: this.lastScreen.x,
      screenY: this.lastScreen.y,
      confidence: 0,
      timestamp: normalizeTimestamp(timestamp, this.now()),
    })
    this.lastReportedAt = this.now()
    return { status: 'cleared', reason }
  }

  expireStale(at = this.now()) {
    if (!this.lastTargetKey || !this.lastSeenAt || at - this.lastSeenAt < this.ttlMs) return false
    this.clear('target_expired', true, at)
    return true
  }

  dispose() {
    this.lastPick = null
    this._cancelExpiry()
  }

  _publish(payload) {
    if (this.assistant && typeof this.assistant.updatePointerTarget === 'function') {
      this.assistant.updatePointerTarget(payload)
    }
    this.hasPublished = true
  }

  _armExpiry() {
    this._cancelExpiry()
    this.expiryTimer = this.setTimer(() => {
      this.expiryTimer = null
      this.expireStale(this.now())
    }, this.ttlMs)
  }

  _cancelExpiry() {
    if (this.expiryTimer !== null) this.clearTimer(this.expiryTimer)
    this.expiryTimer = null
  }
}
