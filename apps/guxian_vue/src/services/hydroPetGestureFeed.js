/**
 * Best-effort WS client for the hydro pet character running on Rock5A's own terminal.
 *
 * Subscribes to the legacy, unauthenticated broadcast topics already emitted by
 * server/local_ws_server.py's LocalWSServer.broadcast() (src/rock5a_main.py:322,377):
 *   - "device/rock5a/gesture": per-frame hand position (src/gesture_ws_payload.py), used for
 *     eye-tracking. Broadcast at gesture-pipeline frame rate — no new backend code required.
 *   - "device/rock5a/status": _collect_terminal_status() every 2s, used only to read the
 *     already-computed gesture.fps field for the auto-degrade watchdog in HydroPetCanvas.vue.
 *
 * Connects to web_manager/server.py's same-origin proxy path "/ws/control" -> ws://127.0.0.1:8770
 * (docs/current_real_deployment_topology_audit.md section 4.4). This is a side connection
 * independent of webTerminalService.js's REST polling; if it fails, callers just see no hand
 * updates and the character settles to center/idle — it must never affect page load.
 */

const RECONNECT_BASE_MS = 1000
const RECONNECT_MAX_MS = 15000

function buildWsUrl() {
  if (typeof window === 'undefined' || !window.location) return ''
  const scheme = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${scheme}//${window.location.host}/ws/control`
}

export class HydroPetGestureFeed {
  constructor({ url = buildWsUrl(), WebSocketImpl = (typeof WebSocket !== 'undefined' ? WebSocket : null) } = {}) {
    this.url = url
    this.WebSocketImpl = WebSocketImpl
    this._ws = null
    this._closedByCaller = false
    this._reconnectDelay = RECONNECT_BASE_MS
    this._reconnectTimer = null
    this.handlers = { hands: [], gestureFps: [], connection: [] }
  }

  onHands(fn) { this.handlers.hands.push(fn); return this }
  onGestureFps(fn) { this.handlers.gestureFps.push(fn); return this }
  onConnectionChange(fn) { this.handlers.connection.push(fn); return this }

  start() {
    if (!this.WebSocketImpl || !this.url) return this
    this._closedByCaller = false
    this._connect()
    return this
  }

  stop() {
    this._closedByCaller = true
    if (this._reconnectTimer) clearTimeout(this._reconnectTimer)
    if (this._ws) {
      try { this._ws.close() } catch (error) { /* already closed */ }
    }
    this._ws = null
  }

  _connect() {
    let socket
    try {
      socket = new this.WebSocketImpl(this.url)
    } catch (error) {
      this._scheduleReconnect()
      return
    }
    this._ws = socket
    socket.onopen = () => {
      this._reconnectDelay = RECONNECT_BASE_MS
      this._emit('connection', true)
    }
    socket.onmessage = (event) => this._handleMessage(event)
    socket.onerror = () => { /* onclose follows; nothing extra to do here */ }
    socket.onclose = () => {
      this._emit('connection', false)
      if (!this._closedByCaller) this._scheduleReconnect()
    }
  }

  _scheduleReconnect() {
    if (this._closedByCaller) return
    this._reconnectTimer = setTimeout(() => this._connect(), this._reconnectDelay)
    this._reconnectDelay = Math.min(this._reconnectDelay * 2, RECONNECT_MAX_MS)
  }

  _handleMessage(event) {
    let message
    try {
      message = JSON.parse(event.data)
    } catch (error) {
      return
    }
    if (!message || message.type !== 'data') return
    if (message.topic === 'device/rock5a/gesture') {
      this._emit('hands', extractHandTargets(message.payload, message.timestamp))
    } else if (message.topic === 'device/rock5a/status') {
      const fps = message.payload && message.payload.gesture && message.payload.gesture.fps
      if (typeof fps === 'number') this._emit('gestureFps', fps)
    }
  }

  _emit(kind, value) {
    for (const fn of this.handlers[kind]) {
      try { fn(value) } catch (error) { /* one bad subscriber must not break the feed */ }
    }
  }
}

/** Mirrors controller.py's on_external_status left/right -> idx 0/1 convention. */
export function extractHandTargets(payload, timestamp) {
  if (!payload || typeof payload !== 'object') return []
  const now = typeof timestamp === 'number' ? timestamp / 1000 : Date.now() / 1000
  const hands = []
  ;['left', 'right'].forEach((name, idx) => {
    const item = payload[name]
    if (item && item.is_active) {
      const x = Number(item.x)
      const y = Number(item.y)
      if (Number.isFinite(x) && Number.isFinite(y)) {
        hands.push({ trackId: idx, timestamp: now, center: [x, y] })
      }
    }
  })
  return hands
}
