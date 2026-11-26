import {
  createTerminalSnapshot,
  isCoreHealthReady,
  reduceTerminalSnapshot,
} from '../utils/webTerminalState.js'

const DEFAULT_TIMEOUT_MS = 3500
const DEFAULT_POLL_MS = 5000
const MAX_POLL_MS = 30000

function safeError(error) {
  if (!error) return 'request_failed'
  if (error.name === 'AbortError') return 'request_timeout'
  return error.message || 'request_failed'
}

export class WebTerminalService {
  constructor(options = {}) {
    this.baseUrl = String(options.baseUrl || '').replace(/\/$/, '')
    // 原生 fetch / 定时器必须以其宿主对象 (globalThis) 为 this 调用，
    // 否则 Chromium 会抛 "TypeError: Illegal invocation"。解绑后必须重新 bind。
    this.fetch = options.fetch
      || (typeof globalThis.fetch === 'function' ? globalThis.fetch.bind(globalThis) : undefined)
    this.timeoutMs = options.timeoutMs || DEFAULT_TIMEOUT_MS
    this.pollMs = options.pollMs || DEFAULT_POLL_MS
    this.setTimeout = options.setTimeoutFn || globalThis.setTimeout.bind(globalThis)
    this.clearTimeout = options.clearTimeoutFn || globalThis.clearTimeout.bind(globalThis)
    this.snapshot = createTerminalSnapshot()
    this.listeners = new Set()
    this.timer = null
    this.running = false
    this.inFlight = false
  }

  subscribe(listener) {
    if (typeof listener !== 'function') return () => {}
    this.listeners.add(listener)
    listener(this.snapshot)
    return () => this.listeners.delete(listener)
  }

  emit() {
    for (const listener of Array.from(this.listeners)) listener(this.snapshot)
  }

  async request(path, options = {}) {
    if (typeof this.fetch !== 'function') throw new Error('fetch_unavailable')
    const controller = new AbortController()
    const timer = this.setTimeout(() => controller.abort(), this.timeoutMs)
    try {
      const response = await this.fetch(`${this.baseUrl}${path}`, {
        ...options,
        signal: controller.signal,
        headers: {
          Accept: 'application/json',
          ...(options.body ? { 'Content-Type': 'application/json' } : {}),
          ...(options.headers || {}),
        },
        cache: options.method === 'POST' ? 'no-store' : 'no-cache',
      })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      return await response.json()
    } finally {
      this.clearTimeout(timer)
    }
  }

  async pollOnce() {
    if (this.inFlight) return this.snapshot
    this.inFlight = true
    try {
      const health = await this.request('/api/health')
      if (!isCoreHealthReady(health)) {
        this.snapshot = reduceTerminalSnapshot(this.snapshot, {
          ok: false,
          health,
          error: `core_${health.status || 'offline'}`,
        })
        return this.snapshot
      }
      const [system, version, network] = await Promise.allSettled([
        this.request('/api/system/status'),
        this.request('/api/system/version'),
        this.request('/api/network/status'),
      ])
      this.snapshot = reduceTerminalSnapshot(this.snapshot, {
        ok: true,
        health,
        system: system.status === 'fulfilled' ? system.value : null,
        version: version.status === 'fulfilled' ? version.value : null,
        network: network.status === 'fulfilled' ? network.value : null,
      })
    } catch (error) {
      this.snapshot = reduceTerminalSnapshot(this.snapshot, {
        ok: false,
        error: safeError(error),
      })
    } finally {
      this.inFlight = false
      this.emit()
    }
    return this.snapshot
  }

  start() {
    if (this.running) return
    this.running = true
    const run = async () => {
      if (!this.running) return
      await this.pollOnce()
      const failures = this.snapshot.consecutiveFailures || 0
      const delay = Math.min(this.pollMs * (2 ** Math.min(failures, 3)), MAX_POLL_MS)
      if (this.running) this.timer = this.setTimeout(run, delay)
    }
    run()
  }

  stop() {
    this.running = false
    if (this.timer) this.clearTimeout(this.timer)
    this.timer = null
  }

  scanWifi() {
    return this.request('/api/network/scan')
  }

  connectWifi(ssid, password) {
    return this.request('/api/network/connect', {
      method: 'POST',
      body: JSON.stringify({ ssid, password }),
    })
  }

  disconnectWifi() {
    return this.request('/api/network/disconnect', {
      method: 'POST',
      body: JSON.stringify({}),
    })
  }
}

export default WebTerminalService
