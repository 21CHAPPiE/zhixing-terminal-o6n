// Native online speech transport. Partials never call the submit callback.
export class StreamingAsrClient {
  constructor({ url, onPartial = () => {}, onFinal = () => {}, onEvent = () => {}, socketFactory = url => new WebSocket(url) }) {
    this.url = url; this.onPartial = onPartial; this.onFinal = onFinal; this.onEvent = onEvent
    this.socketFactory = socketFactory; this.socket = null; this.generation = 0
    this.seenFinals = new Set(); this.lastSequence = 0; this.inputSequence = 0
    this.utterance = 1; this.lastFinal = ''; this.sessionId = null
  }

  async start(rate = 16000) {
    this.cancel()
    const generation = this.generation
    const socket = this.socketFactory(this.url); this.socket = socket
    this.inputSequence = 0; this.lastSequence = 0; this.sessionId = null; this.lastFinal = ''
    return await new Promise((resolve, reject) => {
      let settled = false
      const timer = setTimeout(() => { fail(new Error('streaming_asr_connect_timeout')) }, 10000)
      const done = (error, event) => { if (settled) return; settled = true; clearTimeout(timer); this.startDone = null; error ? reject(error) : resolve(event) }
      this.startDone = done
      const fail = error => {
        done(error)
        if (this.finishReject) this.finishReject(error)
        this.onEvent({ type: 'error', payload: { errorCode: error.message, local: true } })
        this.cancel()
      }
      socket.onopen = () => socket.send(JSON.stringify({ type: 'speech.control', payload: {
        command: 'start', sample_rate: rate, channels: 1, sample_format: 's16le' } }))
      socket.onmessage = message => {
        if (generation !== this.generation || socket !== this.socket) return
        let event
        try { event = JSON.parse(message.data) } catch (_) { fail(new Error('invalid_asr_json')); return }
        const payload = event.payload || {}
        if (event.type === 'error') { fail(new Error(payload.errorCode || 'asr_error')); return }
        if (event.type !== 'speech.transcript' || payload.mock !== false || !Number.isInteger(payload.sequence) || payload.sequence <= 0 || !event.requestId) { fail(new Error('invalid_asr_event')); return }
        if (payload.event === 'ready' && !this.sessionId) {
          this.sessionId = event.sessionId
          done(null, event)
        }
        if (event.sessionId !== this.sessionId || payload.sequence <= this.lastSequence) return
        this.lastSequence = payload.sequence
        this.utterance = payload.utterance
        this.onEvent(event)
        if (payload.event === 'partial' && payload.isFinal === false && payload.text) this.onPartial(payload.text, event)
        if (payload.event === 'final' && payload.isFinal === true) {
          if (payload.text && !this.seenFinals.has(event.requestId)) {
            this.seenFinals.add(event.requestId)
            if (this.seenFinals.size > 512) this.seenFinals.delete(this.seenFinals.values().next().value)
            this.lastFinal = payload.text
            this.onFinal(payload.text, event)
          }
          if (this.finishResolve) { this.finishResolve(this.lastFinal); this.finishResolve = null }
        }
        if (payload.event === 'error') fail(new Error(payload.errorCode || 'asr_error'))
      }
      socket.onerror = () => fail(new Error('streaming_asr_socket_error'))
      socket.onclose = () => { if (generation === this.generation) fail(new Error('streaming_asr_disconnected')) }
    })
  }

  pushPCM(pcm) {
    if (!this.socket || this.socket.readyState !== 1 || !this.sessionId) return false
    const bytes = pcm instanceof ArrayBuffer ? new Uint8Array(pcm) : new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength)
    const buffer = new ArrayBuffer(8 + bytes.byteLength); const view = new DataView(buffer)
    view.setUint32(0, this.utterance, true); view.setUint32(4, ++this.inputSequence, true)
    new Uint8Array(buffer, 8).set(bytes); this.socket.send(buffer)
    return true
  }

  async finish() {
    if (!this.socket || this.socket.readyState !== 1) throw new Error('streaming_asr_disconnected')
    const result = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.finishReject) this.finishReject(new Error('asr_final_timeout'))
        this.cancel()
      }, 5000)
      this.finishResolve = text => { clearTimeout(timer); this.finishReject = null; resolve(text) }
      this.finishReject = error => { clearTimeout(timer); this.finishResolve = null; this.finishReject = null; reject(error) }
      this.socket.send(JSON.stringify({ type: 'speech.control', seq: ++this.inputSequence, payload: { command: 'end' } }))
    })
    return result
  }

  cancel() {
    ++this.generation
    if (this.startDone) this.startDone(new Error('cancelled'))
    if (this.socket) {
      const socket = this.socket; this.socket = null
      if (socket.readyState === 1) socket.send(JSON.stringify({ type: 'speech.control', seq: ++this.inputSequence, payload: { command: 'cancel' } }))
      socket.onmessage = null; socket.onclose = null; socket.onerror = null
      try { socket.close() } catch (_) {}
    }
    this.sessionId = null
    if (this.finishResolve) { this.finishResolve(''); this.finishResolve = null }
  }
}
