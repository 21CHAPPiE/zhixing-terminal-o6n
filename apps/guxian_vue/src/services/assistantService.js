/**
 * AssistantService - 正式Vue应用的Web SDK客户端
 *
 * 创建唯一 AssistantClient，连接 LocalWSServer:8770。
 * 地址和Token来自环境变量。
 * App启动时连接，退出时断开。
 * 注册真实动作，execute调用现有真实Vue/Cesium逻辑。
 */

const PROTOCOL_VERSION = '1.0.0'

/**
 * 简易 JSON Schema 校验器
 */
function validateSchema(args, schema) {
  const errors = []
  if (schema.type === 'object') {
    if (typeof args !== 'object' || args === null || Array.isArray(args)) {
      errors.push('Expected object')
      return { valid: false, errors }
    }
    const required = schema.required || []
    for (const key of required) {
      if (!(key in args)) errors.push(`Missing required field: ${key}`)
    }
    const properties = schema.properties || {}
    for (const [key, rule] of Object.entries(properties)) {
      if (!(key in args)) continue
      const val = args[key]
      if (rule.type === 'string' && typeof val !== 'string') errors.push(`${key}: expected string`)
      else if (rule.type === 'integer' && !Number.isInteger(val)) errors.push(`${key}: expected integer`)
      else if (rule.type === 'number' && typeof val !== 'number') errors.push(`${key}: expected number`)
      else if (rule.type === 'boolean' && typeof val !== 'boolean') errors.push(`${key}: expected boolean`)
    }
  }
  return { valid: errors.length === 0, errors }
}

function generateId(prefix = '') {
  return `${prefix}${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

class AssistantService {
  constructor(clientId) {
    this._ws = null
    this._options = null
    this._actions = new Map()
    this._seq = 0
    this._clientId = clientId || generateId('client-')
    this._sessionId = ''
    this._connected = false
    this._heartbeatTimer = null
    this._reconnectTimer = null
    this._reconnectAttempts = 0
    this._registered = false // 防止重连后重复注册

    this._stateCbs = new Set()
    this._connectCbs = new Set()
    this._disconnectCbs = new Set()
    this._errorCbs = new Set()
  }

  async connect(options) {
    this._options = options
    const origin = options.origin || (typeof window !== 'undefined' ? window.location.origin : 'unknown')

    return new Promise((resolve, reject) => {
      const wsUrl = `${options.url}?token=${encodeURIComponent(options.token)}&origin=${encodeURIComponent(origin)}&clientId=${encodeURIComponent(this._clientId)}`
      let ws
      try { ws = new WebSocket(wsUrl) } catch (e) { reject(e); return }
      this._ws = ws

      ws.onopen = () => {
        this._connected = true
        this._reconnectAttempts = 0
        this._sendHello(origin)
        this._startHeartbeat(options.heartbeatIntervalMs || 5000)
        this._connectCbs.forEach(cb => { try { cb() } catch (_) {} })
        resolve()
      }
      ws.onmessage = (ev) => this._handleMessage(ev.data)
      ws.onerror = () => { if (!this._connected) reject(new Error('WebSocket connection failed')) }
      ws.onclose = () => {
        const wasConnected = this._connected
        this._connected = false
        this._stopHeartbeat()
        if (wasConnected) this._disconnectCbs.forEach(cb => { try { cb() } catch (_) {} })
        if (options.reconnect !== false && this._reconnectAttempts < (options.maxReconnectAttempts || 10)) {
          this._scheduleReconnect()
        }
      }
    })
  }

  disconnect() {
    this._stopHeartbeat()
    if (this._reconnectTimer) { clearTimeout(this._reconnectTimer); this._reconnectTimer = null }
    if (this._ws) {
      this._ws.onclose = null; this._ws.onerror = null; this._ws.onmessage = null
      try { this._ws.close(1000, 'client_disconnect') } catch (_) {}
      this._ws = null
    }
    this._connected = false
    this._sessionId = ''
  }

  get isConnected() { return this._connected }
  get clientId() { return this._clientId }

  // ── 动作注册 ──────────────────────────────────────────

  registerAction(action) {
    this._actions.set(action.name, action)
    this._sendActionCatalog()
    return () => this.unregisterAction(action.name)
  }

  unregisterAction(name) {
    if (this._actions.delete(name)) this._sendActionCatalog()
  }

  getRegisteredActions() {
    return Array.from(this._actions.keys())
  }

  // ── 上下文上报 ────────────────────────────────────────

  updateContext(context) {
    this._send('context.update', context)
  }

  updatePointerTarget(target) {
    this._send('pointer.update', target)
  }

  reportSpeechTranscript(text, isFinal = true, language = 'zh') {
    this._send('speech.transcript', { text, isFinal, language })
  }

  reportTaskResult(taskId, result) {
    this._send('action.result', {
      taskId, success: result.success, summary: result.summary,
      renderDurationMs: result.renderDurationMs || 0, error: result.error,
    })
  }

  cancelTask(taskId, reason = 'user_cancelled') {
    this._send('task.cancel', { taskId, reason })
  }

  undoLastAction(taskId, reason = 'user_undo') {
    this._send('task.undo', { taskId, reason })
  }

  confirmTask(taskId, accepted) {
    this._send('confirmation.response', { taskId, accepted })
  }

  // ── 事件订阅 ──────────────────────────────────────────

  onStateChange(cb) { this._stateCbs.add(cb); return () => this._stateCbs.delete(cb) }
  onConnect(cb) { this._connectCbs.add(cb); return () => this._connectCbs.delete(cb) }
  onDisconnect(cb) { this._disconnectCbs.add(cb); return () => this._disconnectCbs.delete(cb) }
  onError(cb) { this._errorCbs.add(cb); return () => this._errorCbs.delete(cb) }

  // ── 内部方法 ──────────────────────────────────────────

  _send(type, payload) {
    if (!this._ws || this._ws.readyState !== WebSocket.OPEN) return
    this._seq += 1
    const msg = {
      version: PROTOCOL_VERSION,
      type,
      requestId: generateId('req-'),
      sessionId: this._sessionId,
      clientId: this._clientId,
      seq: this._seq,
      timestamp: Date.now(),
      payload,
    }
    try { this._ws.send(JSON.stringify(msg)) } catch (_) {}
  }

  _sendHello(origin) {
    this._seq += 1
    const msg = {
      version: PROTOCOL_VERSION,
      type: 'client.hello',
      requestId: generateId('req-'),
      sessionId: '',
      clientId: this._clientId,
      seq: this._seq,
      timestamp: Date.now(),
      payload: {
        protocolVersion: PROTOCOL_VERSION,
        capabilities: ['pointer', 'speech', 'context', 'actions', 'confirmation', 'undo'],
        origin,
      },
    }
    try { this._ws.send(JSON.stringify(msg)) } catch (_) {}
  }

  _sendActionCatalog() {
    const actions = []
    for (const [, action] of this._actions) {
      actions.push({
        name: action.name,
        description: action.description,
        inputSchema: action.inputSchema,
        riskLevel: action.riskLevel,
      })
    }
    this._send('action.catalog', { actions })
    this._registered = true
  }

  _startHeartbeat(intervalMs) {
    this._stopHeartbeat()
    this._heartbeatTimer = setInterval(() => {
      this._send('heartbeat', {})
    }, intervalMs)
  }

  _stopHeartbeat() {
    if (this._heartbeatTimer) { clearInterval(this._heartbeatTimer); this._heartbeatTimer = null }
  }

  _scheduleReconnect() {
    if (this._reconnectTimer) return
    this._reconnectAttempts += 1
    const baseDelay = 1000
    const maxDelay = 30000
    const delay = Math.min(baseDelay * Math.pow(2, this._reconnectAttempts), maxDelay)
    this._reconnectTimer = setTimeout(() => {
      this._reconnectTimer = null
      if (this._options) {
        this.connect(this._options).catch(() => {})
      }
    }, delay)
  }

  _handleMessage(data) {
    let msg
    try { msg = JSON.parse(data) } catch (_) { return }
    if (!msg || typeof msg !== 'object') return

    const type = msg.type || ''

    // 处理服务器 hello
    if (type === 'server.hello' || type === 'connected') {
      this._sessionId = (msg.payload && msg.payload.sessionId) || msg.sessionId || ''
      // 重连后不重复注册，只在首次或动作变化时发送 catalog
      if (this._actions.size > 0 && !this._registered) {
        this._sendActionCatalog()
      }
      return
    }

    // 处理 action.invoke
    if (type === 'action.invoke') {
      this._handleActionInvoke(msg)
      return
    }

    // 处理 task.status
    if (type === 'task.status') {
      const payload = msg.payload || {}
      this._stateCbs.forEach(cb => {
        try { cb(payload.state, payload.taskId, payload) } catch (_) {}
      })
      return
    }

    // 处理 confirmation.request
    if (type === 'confirmation.request') {
      // 交给上层处理
      this._stateCbs.forEach(cb => {
        try { cb('CONFIRMING', msg.payload.taskId, msg.payload) } catch (_) {}
      })
      return
    }

    // 处理 task.undo
    if (type === 'task.undo') {
      this._handleTaskUndo(msg)
      return
    }

    // 处理 error
    if (type === 'task.error' || type === 'error') {
      this._errorCbs.forEach(cb => {
        try { cb(msg.payload || {}) } catch (_) {}
      })
      return
    }

    // heartbeat ack
    if (type === 'heartbeat.ack') return
  }

  async _handleActionInvoke(msg) {
    const payload = msg.payload || {}
    const taskId = payload.taskId
    const actionName = payload.actionName
    const args = payload.arguments || {}
    const undoToken = payload.undoToken || null

    const action = this._actions.get(actionName)
    if (!action) {
      this.reportTaskResult(taskId, {
        success: false,
        summary: `Action not found: ${actionName}`,
        error: 'ACTION_NOT_FOUND',
      })
      return
    }

    // Schema 校验
    const validation = validateSchema(args, action.inputSchema || {})
    if (!validation.valid) {
      this.reportTaskResult(taskId, {
        success: false,
        summary: `Schema validation failed: ${validation.errors.join(', ')}`,
        error: 'SCHEMA_INVALID',
      })
      return
    }

    // 执行真实动作
    try {
      const context = { taskId, sessionId: this._sessionId, undoToken }
      const result = await action.execute(args, context)
      this.reportTaskResult(taskId, result)
    } catch (e) {
      this.reportTaskResult(taskId, {
        success: false,
        summary: e.message || 'Execution error',
        error: 'EXECUTION_ERROR',
      })
    }
  }

  async _handleTaskUndo(msg) {
    const payload = msg.payload || {}
    const taskId = payload.taskId
    const actionName = payload.actionName || ''

    // 查找对应动作的 undo 回调
    const action = this._actions.get(actionName)
    if (action && typeof action.undo === 'function') {
      try {
        const context = { taskId, sessionId: this._sessionId, undoToken: payload.undoToken || null }
        await action.undo(context)
      } catch (e) {
        console.error('[AssistantService] undo error:', e)
      }
    }
  }
}

export { AssistantService, validateSchema, PROTOCOL_VERSION }
