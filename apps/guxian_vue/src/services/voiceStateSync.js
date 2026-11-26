// Voice-state display sync (stage 4). Display only: it never starts, stops or owns voice.
//
// The voice-owner terminal page reports one state over its device-session control socket;
// the backend broadcasts it as a `data` frame on VOICE_STATE_TOPIC; the business dashboard
// shows it on its floating orb. Priority: speaking > confirming > thinking > listening > idle.
export const VOICE_STATES = Object.freeze(['idle', 'listening', 'thinking', 'speaking', 'confirming'])
export const VOICE_STATE_TOPIC = 'device/o6n/voice_state'

export function deriveVoiceState({ speaking, confirming, thinking, listening } = {}) {
  if (speaking) return 'speaking'
  if (confirming) return 'confirming'
  if (thinking) return 'thinking'
  if (listening) return 'listening'
  return 'idle'
}

export class VoiceStateReporter {
  constructor({ read, send, enabled = () => true, now = () => Date.now(),
    setIntervalFn = (fn, ms) => globalThis.setInterval(fn, ms),
    clearIntervalFn = id => globalThis.clearInterval(id), pollMs = 200, refreshMs = 5000 }) {
    Object.assign(this, { read, send, enabled, now, setIntervalFn, clearIntervalFn, pollMs, refreshMs })
    this.timer = null
    this.last = null
    this.sentAt = -Infinity
  }

  start() {
    if (this.timer) return
    this.timer = this.setIntervalFn(() => this.tick(), this.pollMs)
    this.tick()
  }

  tick() {
    if (!this.enabled()) return
    let state
    try { state = deriveVoiceState(this.read()) } catch (_) { return }
    const at = this.now()
    if (state === this.last && at - this.sentAt < this.refreshMs) return
    // A failed send (socket not open yet) is retried on the next tick.
    if (this.send({ type: 'voice_state', state, at }) !== false) {
      this.last = state
      this.sentAt = at
    }
  }

  stop() {
    if (this.timer) this.clearIntervalFn(this.timer)
    this.timer = null
  }
}

export const VOICE_STATE_VIEW = Object.freeze({
  listening: Object.freeze({ orbState: 'listening', label: '正在听…' }),
  thinking: Object.freeze({ orbState: 'thinking', label: '正在思考…' }),
  speaking: Object.freeze({ orbState: 'answering', label: '正在播报…' }),
  confirming: Object.freeze({ orbState: 'confirming', label: '等待确认' }),
})

// Dashboard side: the latest reported state, falling back to idle when reports stop.
export class RemoteVoiceState {
  constructor({ onChange = () => {}, staleMs = 15000,
    setTimeoutFn = (fn, ms) => globalThis.setTimeout(fn, ms),
    clearTimeoutFn = id => globalThis.clearTimeout(id) } = {}) {
    Object.assign(this, { onChange, staleMs, setTimeoutFn, clearTimeoutFn })
    this.state = 'idle'
    this.timer = null
  }

  apply(state) {
    const next = VOICE_STATES.includes(state) ? state : 'idle'
    if (this.timer) this.clearTimeoutFn(this.timer)
    this.timer = next === 'idle' ? null : this.setTimeoutFn(() => this.apply('idle'), this.staleMs)
    if (next !== this.state) {
      this.state = next
      this.onChange(next)
    }
  }

  dispose() {
    if (this.timer) this.clearTimeoutFn(this.timer)
    this.timer = null
  }
}
