// Orchestration only: reuse the existing SDK, device session and media services.
// This page is a requester, never a pretend provider of remote water actions.
export function localTerminalContext(location) {
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  const base = `${protocol}//${location.host}`
  return Object.freeze({
    deviceId: 'local-terminal', deviceName: '本机终端',
    host: location.hostname, controlPort: Number(location.port || (protocol === 'wss:' ? 443 : 80)),
    audioPort: Number(location.port || (protocol === 'wss:' ? 443 : 80)),
    controlPath: '/ws/control', audioPath: '/ws/audio',
    controlWsUrl: `${base}/ws/control`, assistantWsUrl: `${base}/ws/control`,
    audioWsUrl: `${base}/ws/audio`, token: '', discoverySource: 'SAME_ORIGIN',
  })
}

export class TerminalInteraction {
  constructor({ session, gesture, voice, assistant, connectAssistant, disconnectAssistant,
    connectMedia, context, onChange = () => {}, onFeedback = () => {},
    now = () => Date.now(), setIntervalFn = (fn, ms) => globalThis.setInterval(fn, ms),
    clearIntervalFn = id => globalThis.clearInterval(id) }) {
    Object.assign(this, { session, gesture, voice, assistant, connectAssistant,
      disconnectAssistant, connectMedia, context, onChange, onFeedback, now, setIntervalFn, clearIntervalFn })
    this.state = { protocolReady: false, control: 'offline', audio: 'idle',
      error: '', task: null, confirmation: null, cursor: null, awaitingReply: false, plan: null }
    this.announcedPlans = new Set()
    this.unsubscribers = []
    this.active = false
    this.connecting = false
    this.generation = 0
    this.feedbackIds = new Set()
    this.activeSpeechRequest = null
    this.retiredSpeechRequests = new Set()
  }

  emit(patch = {}) {
    this.state = { ...this.state, ...patch }
    this.onChange(this.state)
  }

  start() {
    if (this.active) return
    this.active = true
    this.watchdog = this.setIntervalFn(() => {
      if (this.state.protocolReady && this.now() - this.lastAckAt > 15000) {
        this.emit({ protocolReady: false, confirmation: null, error: '助手心跳超时，输入已暂停' })
      }
      // Display state only: never show "thinking" forever if an answer is lost.
      if (this.state.awaitingReply && this.now() - this.submittedAt > 45000) this.emit({ awaitingReply: false })
    }, 1000)
    this.unsubscribers.push(this.session.subscribe('status', status => {
      this.emit({ control: status.control, audio: status.audio,
        ...(status.control !== 'connected' ? { cursor: null } : {}) })
    }))
    this.unsubscribers.push(this.gesture.onGesture(frame => {
      this.emit({ cursor: { ...frame, ...this.gesture.cursorClass } })
    }))
    this.unsubscribers.push(this.assistant.onDisconnect(() => {
      this.voice.cancelSpeechTurn?.()
      this.runtimeAccepted = false
      this.emit({ protocolReady: false, confirmation: null, cursor: null, awaitingReply: false, error: '助手连接已断开，正在重连' })
    }))
    this.unsubscribers.push(this.assistant.onProtocolMessage(message => this.receive(message)))
    if (typeof this.gesture.onAction === 'function') {
      // Two-fist exit = back to standby: the Runtime forgets the conversation memory.
      this.unsubscribers.push(this.gesture.onAction(action => {
        if (action === 'exit_system') this.resetConversation()
      }))
    }
    return this.connect()
  }

  async connect() {
    if (!this.active || this.connecting || (this.assistant.isConnected && this.state.protocolReady)) return
    if (!this.mediaConnected) {
      try {
        this.connectMedia(this.context)
        this.mediaConnected = true
      } catch (_) {
        this.voice.disconnect()
        this.gesture.disconnect()
        this.emit({ error: '终端媒体连接失败，可重试', protocolReady: false })
        return false
      }
    }
    if (this.assistant.isConnected) {
      this.disconnectAssistant()
      this.runtimeAccepted = false
    }
    this.connecting = true
    const generation = this.generation
    try {
      const connected = await this.connectAssistant(this.context)
      if (!this.active || generation !== this.generation) return
      if (!connected) this.emit({ error: '助手连接未建立', protocolReady: false })
    } catch (_) {
      if (this.active && generation === this.generation) {
        this.emit({ error: '助手连接失败，可重试', protocolReady: false })
      }
    } finally {
      this.connecting = false
    }
  }

  receive(message) {
    if (!this.active) return
    const payload = message.payload || {}
    if (message.type === 'task.status' && !payload.actionName
      && this.retiredSpeechRequests.has(message.correlationId)) return
    if (message.requestId && ['task.status', 'confirmation.request', 'task.undo.ack', 'task.error'].includes(message.type)) {
      if (this.feedbackIds.has(message.requestId)) return
      this.feedbackIds.add(message.requestId)
      if (this.feedbackIds.size > 256) this.feedbackIds.delete(this.feedbackIds.values().next().value)
    }
    if (message.type === 'connected') {
      const runtime = message.runtime || {}
      this.runtimeAccepted = runtime.enabled === true && runtime.started === true
        && runtime.protocol_adapter === true && runtime.mock !== true
      this.emit({ protocolReady: false, error: this.runtimeAccepted ? '' : '生产 Runtime 未就绪' })
    } else if (message.type === 'heartbeat.ack' && this.runtimeAccepted) {
      this.lastAckAt = this.now()
      this.emit({ protocolReady: true, error: '' })
      this.assistant.updateContext({ route: '/guxian/', clientRole: 'local_terminal',
        selectedObject: null, activePanel: null, activeLayers: [] })
    } else if (message.type === 'confirmation.request') {
      const plan = payload.plan || this.state.plan
      this.emit({ confirmation: payload, error: '', awaitingReply: false, plan,
        ...(payload.thought ? { thought: payload.thought } : {}) })
      this.onFeedback({ text: payload.humanReadableSummary || '操作需要确认', pending: false })
      this.announcePlan(payload.plan)
      if (this.voice.queuedTTS) Promise.resolve(this.voice.speak('请确认是否执行')).catch(() => {})
    } else if (message.type === 'task.status') {
      const plan = payload.plan || null
      // An intermediate step of a running plan is not the end of the turn.
      const planRunning = Boolean(plan && plan.state === 'running')
      const terminal = !planRunning && ['COMPLETED', 'ERROR', 'FAILED', 'CANCELLED', 'CANCELED', 'UNDONE'].includes(payload.state)
      const thought = payload.output?.thought || plan?.thought || ''
      this.emit({ task: payload, confirmation: null, error: '', thought, awaitingReply: !terminal,
        ...(plan ? { plan } : {}) })
      this.onFeedback({ text: payload.summary || payload.state, thought, pending: !terminal })
      if (this.announcePlan(plan)) {
        // The plan's short spoken description replaces the first step's progress line.
      } else if (payload.state === 'COMPLETED' && payload.summary && !planRunning) {
        // Half duplex: do not feed terminal speech back into the ASR input.
        if (!this.voice.queuedTTS) this.voice.stopListening()
        Promise.resolve(this.voice.speak(payload.summary, { speech: payload.output?.speech })).then(ok => {
          if (this.active && ok === false) this.emit({ error: '文字回复已收到，语音播放未成功' })
        }).catch(() => { if (this.active) this.emit({ error: '语音播放失败' }) })
      } else if (['CANCELLED', 'CANCELED'].includes(payload.state)) {
        if (this.voice.queuedTTS) Promise.resolve(this.voice.speak('已取消')).catch(() => {})
      }
    } else if (message.type === 'task.undo.ack') {
      this.emit({ task: { ...payload, state: 'UNDONE' }, confirmation: null, error: '', awaitingReply: false })
      this.onFeedback({ text: '撤销回执已收到', pending: false })
      if (this.voice.queuedTTS) Promise.resolve(this.voice.speak('已撤销')).catch(() => {})
    } else if (message.type === 'task.error' || message.type === 'error') {
      const error = payload.errorMessage || payload.message || payload.errorCode || '任务失败'
      // An unrelated utterance refused while a confirmation is still pending must not hide it.
      const keepConfirmation = payload.errorCode === 'TASK_STATE_INVALID'
        && this.state.confirmation && this.state.confirmation.taskId === payload.taskId
      this.emit({ error, confirmation: keepConfirmation ? this.state.confirmation : null, awaitingReply: false,
        ...(payload.plan ? { plan: payload.plan } : {}) })
      this.onFeedback({ text: error, pending: false, error: true })
      if (payload.errorCode === 'CONFIRMATION_EXPIRED' && this.voice.queuedTTS) {
        Promise.resolve(this.voice.speak('确认已超时，已取消')).catch(() => {})
      }
    }
  }

  submit(text, language = 'zh', transcriptMetadata = null) {
    if (!this.state.protocolReady || !this.assistant.isConnected) {
      this.emit({ error: '助手协议未就绪，输入未提交' })
      this.onFeedback({ text: '助手协议未就绪，输入未提交', pending: false, error: true })
      return false
    }
    const value = String(text || '').trim()
    if (!value) return false
    this.voice.beginSpeechTurn?.()
    if (this.activeSpeechRequest) this.retiredSpeechRequests.add(this.activeSpeechRequest)
    if (this.retiredSpeechRequests.size > 32) this.retiredSpeechRequests.delete(this.retiredSpeechRequests.values().next().value)
    const metadata = { ...transcriptMetadata, requestId: transcriptMetadata?.requestId || `speech-${Date.now()}-${Math.random().toString(16).slice(2)}` }
    this.activeSpeechRequest = metadata.requestId
    this.assistant.reportSpeechTranscript(value, true, language, metadata)
    this.submittedAt = this.now()
    this.emit({ awaitingReply: true, plan: null })
    return true
  }

  // Speak a new plan's one-line description once (AGENT_PLAN_ENABLED on the Runtime).
  announcePlan(plan) {
    if (!plan || !plan.planId || !plan.speech || this.announcedPlans.has(plan.planId)) return false
    this.announcedPlans.add(plan.planId)
    if (this.announcedPlans.size > 32) this.announcedPlans.delete(this.announcedPlans.values().next().value)
    if (!this.voice.queuedTTS) this.voice.stopListening()
    Promise.resolve(this.voice.speak(plan.speech)).catch(() => {})
    return true
  }

  resetConversation() {
    this.emit({ plan: null })
    if (!this.state.protocolReady || !this.assistant.isConnected) return false
    this.assistant.updateContext({ conversationReset: this.now() })
    return true
  }

  confirm(accepted) {
    const confirmation = this.state.confirmation
    if (!this.state.protocolReady || !confirmation) return false
    this.voice.stopSpeaking?.()
    this.assistant.confirmTask(confirmation.taskId, accepted)
    this.emit({ confirmation: null })
    return true
  }

  undo() {
    if (!this.state.protocolReady || !this.state.task?.taskId || !this.state.task.actionName
      || this.state.task.state !== 'COMPLETED') return false
    this.voice.stopSpeaking?.()
    this.assistant.undoLastAction(this.state.task.taskId)
    return true
  }

  stop() {
    this.active = false
    this.clearIntervalFn(this.watchdog)
    this.generation++
    this.runtimeAccepted = false
    this.unsubscribers.splice(0).forEach(unsubscribe => { if (typeof unsubscribe === 'function') unsubscribe() })
    this.disconnectAssistant()
    this.voice.disconnect()
    this.gesture.disconnect()
    this.mediaConnected = false
    this.emit({ protocolReady: false, confirmation: null, cursor: null, awaitingReply: false })
  }
}
