/**
 * 多模态智能交互系统 - 标准 Web SDK
 *
 * 核心特性:
 * - AssistantClient: 通用Web客户端，不依赖Vue
 * - registerAction(): 动作注册，execute函数保留在网页内存中
 * - 只将动作描述、Schema和风险级别发送给Python
 * - 支持确认、取消、纠错和撤销
 * - 完整TypeScript类型
 *
 * @module @multimodal/web-sdk
 */

// ── 协议常量 ──────────────────────────────────────────────

export const PROTOCOL_VERSION = '1.0.0'


export type MessageType =
  | 'client.hello' | 'client.auth' | 'client.ready' | 'heartbeat' | 'heartbeat.ack' | 'connected' | 'server.hello'
  | 'action.catalog' | 'action.catalog.ack'
  | 'context.update' | 'pointer.update'
  | 'speech.transcript' | 'intent.resolved'
  | 'confirmation.request' | 'confirmation.response'
  | 'action.invoke' | 'action.result'
  | 'task.status' | 'task.cancel' | 'task.correct' | 'task.undo' | 'task.undo.ack' | 'task.error'
  | 'task.graph.sync' | 'task.graph'

export type RiskLevel = 'read' | 'write' | 'critical'

export type TaskState =
  | 'IDLE' | 'LISTENING' | 'UNDERSTANDING' | 'CONFIRMING'
  | 'EXECUTING' | 'COMPLETED' | 'CANCELLED' | 'ERROR'

export interface MessageEnvelope {
  version: string
  type: MessageType
  requestId: string
  correlationId?: string
  conversationId?: string
  idempotencyKey?: string
  sessionId: string
  clientId: string
  seq: number
  timestamp: number
  payload: Record<string, any>
  runtime?: Record<string, any>
}

// ── SDK 类型 ──────────────────────────────────────────────

export interface ActionDescriptor {
  name: string
  description: string
  inputSchema: Record<string, any>
  outputSchema?: Record<string, any>
  riskLevel: RiskLevel
  timeout?: number
}

export interface ContextUpdatePayload {
  pageId?: string
  route?: string
  openPanels?: string[]
  selectedObject?: Record<string, any> | null
  mapRange?: { west: number; south: number; east: number; north: number } | null
  layers?: string[]
  availableActions?: string[]
  activePanel?: string | null
  activeLayers?: string[]
  mapView?: Record<string, any> | null
  clientRole?: string
}

export interface PointerUpdatePayload {
  objectId: string
  objectType: string
  displayName: string
  confidence: number
  screenX: number
  screenY: number
  timestamp: number
}

export interface ConfirmationRequestPayload {
  taskId: string
  conversationId: string
  rootTaskId: string
  parentTaskId: string | null
  revision: number
  actionName: string
  humanReadableSummary: string
  arguments: Record<string, any>
  riskLevel: RiskLevel
  expiresAt: number
}

export interface ActionInvokePayload {
  taskId: string
  conversationId: string
  rootTaskId: string
  parentTaskId: string | null
  revision: number
  idempotencyKey: string
  actionName: string
  arguments: Record<string, any>
  undoToken: string | null
}

export interface ActionContext {
  taskId: string
  sessionId: string
  undoToken: string | null
}

export interface ActionResult {
  success: boolean
  summary?: string
  renderDurationMs?: number
  error?: string
  errorCode?: string
  output?: Record<string, any>
  undoToken?: string
}

export interface ActionRegistration {
  name: string
  description: string
  inputSchema: Record<string, any>
  outputSchema?: Record<string, any>
  riskLevel: RiskLevel
  timeout?: number
  execute: (args: Record<string, any>, context: ActionContext) => Promise<ActionResult>
  undo?: (undoContext: ActionContext) => Promise<void>
}

export interface ConnectOptions {
  connectTimeoutMs?: number
  url: string
  token: string
  clientRole?: string
  origin?: string
  heartbeatIntervalMs?: number
  reconnect?: {
    enabled: boolean
    baseDelayMs?: number
    maxDelayMs?: number
    maxAttempts?: number
  }
}

export type StateChangeCallback = (state: TaskState, taskId: string, meta?: any) => void
export type ConfirmationCallback = (request: ConfirmationRequestPayload) => void
export type ErrorCallback = (error: { errorCode: string; errorMessage: string; taskId?: string }) => void
export type ConnectCallback = () => void

// ── 辅助函数 ──────────────────────────────────────────────

function generateId(prefix: string = ''): string {
  return `${prefix}${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

const ACTION_NAME_PATTERN = /^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$/

function resolveLocalRef(ref: string, rootSchema: Record<string, any>): Record<string, any> | null {
  if (!ref.startsWith('#/')) return null
  return ref.slice(2).split('/').reduce<any>((value, segment) => {
    if (value == null) return null
    return value[segment.replace(/~1/g, '/').replace(/~0/g, '~')]
  }, rootSchema)
}

function typeMatches(value: any, expected: string): boolean {
  if (expected === 'null') return value === null
  if (expected === 'array') return Array.isArray(value)
  if (expected === 'object') return value !== null && typeof value === 'object' && !Array.isArray(value)
  if (expected === 'integer') return Number.isInteger(value)
  if (expected === 'number') return typeof value === 'number' && Number.isFinite(value)
  return typeof value === expected
}

function validateValue(value: any, schema: Record<string, any>, root: Record<string, any>, path: string, errors: string[]): void {
  if (!schema || typeof schema !== 'object') return
  if (schema.$ref) {
    const resolved = resolveLocalRef(schema.$ref, root)
    if (!resolved) errors.push(`${path}: unresolved schema reference ${schema.$ref}`)
    else validateValue(value, resolved, root, path, errors)
    return
  }
  if (Array.isArray(schema.oneOf)) {
    const matches = schema.oneOf.filter((candidate: Record<string, any>) => {
      const candidateErrors: string[] = []
      validateValue(value, candidate, root, path, candidateErrors)
      return candidateErrors.length === 0
    })
    if (matches.length !== 1) errors.push(`${path}: expected exactly one matching schema`)
    return
  }
  if (Object.prototype.hasOwnProperty.call(schema, 'const') && value !== schema.const) {
    errors.push(`${path}: expected constant ${JSON.stringify(schema.const)}`); return
  }
  if (Array.isArray(schema.enum) && !schema.enum.includes(value)) {
    errors.push(`${path}: expected one of ${schema.enum.join(', ')}`); return
  }
  const expected = Array.isArray(schema.type) ? schema.type : (schema.type ? [schema.type] : [])
  if (expected.length && !expected.some((type: string) => typeMatches(value, type))) {
    errors.push(`${path}: expected ${expected.join(' or ')}`); return
  }
  if (typeof value === 'string') {
    if (schema.minLength !== undefined && value.length < schema.minLength) errors.push(`${path}: too short`)
    if (schema.maxLength !== undefined && value.length > schema.maxLength) errors.push(`${path}: too long`)
    if (schema.pattern && !(new RegExp(schema.pattern)).test(value)) errors.push(`${path}: invalid format`)
  }
  if (typeof value === 'number') {
    if (schema.minimum !== undefined && value < schema.minimum) errors.push(`${path}: must be >= ${schema.minimum}`)
    if (schema.maximum !== undefined && value > schema.maximum) errors.push(`${path}: must be <= ${schema.maximum}`)
  }
  if (Array.isArray(value)) {
    if (schema.minItems !== undefined && value.length < schema.minItems) errors.push(`${path}: too few items`)
    if (schema.maxItems !== undefined && value.length > schema.maxItems) errors.push(`${path}: too many items`)
    if (schema.items) value.forEach((item, index) => validateValue(item, schema.items, root, `${path}[${index}]`, errors))
  }
  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    const properties = schema.properties || {}
    for (const key of schema.required || []) {
      if (!Object.prototype.hasOwnProperty.call(value, key)) errors.push(`${path}.${key}: required`)
    }
    for (const [key, child] of Object.entries(properties)) {
      if (Object.prototype.hasOwnProperty.call(value, key)) validateValue(value[key], child as Record<string, any>, root, `${path}.${key}`, errors)
    }
    if (schema.additionalProperties === false) {
      for (const key of Object.keys(value)) {
        if (!Object.prototype.hasOwnProperty.call(properties, key)) errors.push(`${path}.${key}: unexpected property`)
      }
    }
  }
}

/**
 * 简易 JSON Schema 校验器
 */
export function validateSchema(args: Record<string, any>, schema: Record<string, any>): { valid: boolean; errors: string[] } {
  const errors: string[] = []
  validateValue(args, schema || {}, schema || {}, '$', errors)
  return { valid: errors.length === 0, errors }
}

// ── AssistantClient ───────────────────────────────────────

export class AssistantClient {
  private _ws: WebSocket | null = null
  private _options: ConnectOptions | null = null
  private _actions: Map<string, ActionRegistration> = new Map()
  private _seq: number = 0
  private _clientId: string
  private _conversationId: string
  private _sessionId: string = ''
  private _undoResultAck = false
  private _lastCloseCode: number | null = null
  private _lastCloseReason: string = ''
  private _connected: boolean = false
  private _connectTimer: ReturnType<typeof setTimeout> | null = null
  private _cancelConnect: (() => void) | null = null
  private _heartbeatTimer: ReturnType<typeof setInterval> | null = null
  private _reconnectTimer: ReturnType<typeof setTimeout> | null = null
  private _reconnectAttempts: number = 0

  private _messageCbs: Set<(message: MessageEnvelope) => void> = new Set()
  private _stateCbs: Set<StateChangeCallback> = new Set()
  private _confirmCbs: Set<ConfirmationCallback> = new Set()
  private _errorCbs: Set<ErrorCallback> = new Set()
  private _connectCbs: Set<ConnectCallback> = new Set()
  private _disconnectCbs: Set<ConnectCallback> = new Set()
  private _taskGraphCbs: Set<(payload: any) => void> = new Set()

  constructor(clientId?: string) {
    this._clientId = clientId || generateId('client-')
    this._conversationId = generateId('conversation-')
  }

  // ── 连接 ──────────────────────────────────────────────

  async connect(options: ConnectOptions): Promise<void> {
    this._options = options
    const origin = options.origin || (typeof window !== 'undefined' ? window.location.origin : 'unknown')

    return new Promise((resolve, reject) => {
      const finish = (error?: Error) => {
        if (this._connectTimer) clearTimeout(this._connectTimer)
        this._connectTimer = null
        this._cancelConnect = null
        if (error) reject(error)
        else resolve()
      }
      this._cancelConnect = () => finish(new Error('WebSocket connection cancelled'))
      const wsUrl = `${options.url}?token=${encodeURIComponent(options.token)}&origin=${encodeURIComponent(origin)}&clientId=${encodeURIComponent(this._clientId)}&clientRole=${encodeURIComponent(options.clientRole || '')}`
      let ws: WebSocket
      try { ws = new WebSocket(wsUrl) } catch (e) { finish(e as Error); return }
      this._ws = ws
      this._connectTimer = setTimeout(() => {
        finish(new Error('WebSocket connection timed out'))
        try { ws.close(1000, 'connect_timeout') } catch (_) {}
      }, options.connectTimeoutMs || 10000)

      ws.onopen = () => {
        this._connected = true
        this._reconnectAttempts = 0
        this._sendHello(origin)
        this._startHeartbeat(options.heartbeatIntervalMs || 5000)
        this._connectCbs.forEach(cb => { try { cb() } catch (_) {} })
        finish()
      }
      ws.onmessage = (ev) => this._handleMessage(ev.data)
      ws.onerror = () => { if (!this._connected) finish(new Error('WebSocket connection failed')) }
      ws.onclose = (event) => {
        this._lastCloseCode = Number.isFinite(event.code) ? event.code : null
        this._lastCloseReason = event.reason || ''
        const wasConnected = this._connected
        if (!wasConnected) finish(new Error('WebSocket closed before connection'))
        this._connected = false
        this._stopHeartbeat()
        if (wasConnected) this._disconnectCbs.forEach(cb => { try { cb() } catch (_) {} })
        if (options.reconnect?.enabled !== false && this._reconnectAttempts < (options.reconnect?.maxAttempts || 10)) {
          this._scheduleReconnect()
        }
      }
    })
  }

  disconnect(): void {
    if (this._cancelConnect) this._cancelConnect()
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

  get isConnected(): boolean { return this._connected }
  get clientId(): string { return this._clientId }
  get sessionId(): string { return this._sessionId }
  get lastCloseCode(): number | null { return this._lastCloseCode }
  get lastCloseReason(): string { return this._lastCloseReason }
  get conversationId(): string { return this._conversationId }

  // ── 动作注册 ──────────────────────────────────────────

  registerAction(action: ActionRegistration): () => void {
    if (!action || !ACTION_NAME_PATTERN.test(action.name || '') || typeof action.execute !== 'function') return () => {}
    this._actions.set(action.name, action)
    this._sendActionCatalog()
    return () => this.unregisterAction(action.name)
  }

  unregisterAction(name: string): void {
    if (this._actions.delete(name)) this._sendActionCatalog()
  }

  getRegisteredActions(): string[] { return Array.from(this._actions.keys()) }

  _validateArgs(name: string, args: Record<string, any>): [boolean, string[]] {
    const action = this._actions.get(name)
    if (!action) return [false, [`Action "${name}" not registered`]]
    const result = validateSchema(args, action.inputSchema)
    return [result.valid, result.errors]
  }

  // ── 上下文上报 ────────────────────────────────────────

  updateContext(context: ContextUpdatePayload): void {
    this._send('context.update', context as any)
  }

  updatePointerTarget(target: PointerUpdatePayload): void {
    this._send('pointer.update', target as any)
  }

  reportSpeechTranscript(text: string, isFinal: boolean = true, language: string = 'zh',
    metadata: { requestId?: string; idempotencyKey?: string; source?: Record<string, any> } = {}): void {
    this._send('speech.transcript', { ...(metadata.source || {}), text, isFinal, language }, metadata)
  }

  reportTaskResult(
    taskId: string,
    result: ActionResult,
    actionName: string = '',
    correlationId: string = '',
    lifecycle: Partial<ActionInvokePayload> = {},
  ): void {
    const output = result.output || null
    this._send('action.result', {
      taskId,
      conversationId: lifecycle.conversationId || this._conversationId,
      rootTaskId: lifecycle.rootTaskId || taskId,
      parentTaskId: lifecycle.parentTaskId || null,
      revision: lifecycle.revision || 1,
      actionName, success: result.success, summary: result.summary || '',
      renderDurationMs: result.renderDurationMs || 0,
      error: result.error || result.errorCode,
      errorCode: result.errorCode || result.error,
      output,
      undoToken: result.undoToken || output?.undoToken || null,
    }, { correlationId })
  }

  // ── 任务控制 ──────────────────────────────────────────

  cancelTask(taskId: string, reason: string = 'user_cancelled'): void {
    this._send('task.cancel', { taskId, reason })
  }

  correctTask(taskId: string, reason: string = 'user_corrected'): void {
    this._send('task.correct', { taskId, reason })
  }

  undoLastAction(taskId: string, reason: string = 'user_undo'): void {
    this._send('task.undo', { taskId, reason })
  }

  syncTaskGraph(rootTaskId: string): void {
    this._send('task.graph.sync', { rootTaskId })
  }

  // ── 确认响应 ──────────────────────────────────────────

  confirmTask(taskId: string, accepted: boolean): void {
    this._send('confirmation.response', { taskId, accepted })
  }

  // ── 事件订阅 ──────────────────────────────────────────

  onProtocolMessage(cb: (message: MessageEnvelope) => void): () => void {
    this._messageCbs.add(cb); return () => this._messageCbs.delete(cb)
  }

  onStateChange(cb: StateChangeCallback): () => void {
    this._stateCbs.add(cb); return () => this._stateCbs.delete(cb)
  }

  onConfirmationRequest(cb: ConfirmationCallback): () => void {
    this._confirmCbs.add(cb); return () => this._confirmCbs.delete(cb)
  }

  onTaskGraphUpdate(cb: (payload: any) => void): () => void {
    this._taskGraphCbs.add(cb); return () => this._taskGraphCbs.delete(cb)
  }

  onError(cb: ErrorCallback): () => void {
    this._errorCbs.add(cb); return () => this._errorCbs.delete(cb)
  }

  onConnect(cb: ConnectCallback): () => void {
    this._connectCbs.add(cb); return () => this._connectCbs.delete(cb)
  }

  onDisconnect(cb: ConnectCallback): () => void {
    this._disconnectCbs.add(cb); return () => this._disconnectCbs.delete(cb)
  }

  // ── 内部方法 ──────────────────────────────────────────

  private _nextSeq(): number { return ++this._seq }

  private _send(
    type: MessageType,
    payload: Record<string, any>,
    metadata: { requestId?: string; correlationId?: string; idempotencyKey?: string } = {},
  ): void {
    if (!this._ws || this._ws.readyState !== WebSocket.OPEN) return
    const msg: MessageEnvelope = {
      version: PROTOCOL_VERSION, type, requestId: metadata.requestId || generateId('req-'),
      correlationId: metadata.correlationId || '',
      conversationId: this._conversationId,
      idempotencyKey: metadata.idempotencyKey || '',
      sessionId: this._sessionId, clientId: this._clientId,
      seq: this._nextSeq(), timestamp: Date.now(), payload,
    }
    try { this._ws.send(JSON.stringify(msg)) } catch (e) { console.error('[SDK] send failed:', e) }
  }

  private _sendHello(origin: string): void {
    this._send('client.hello', {
      clientVersion: PROTOCOL_VERSION,
      capabilities: ['context', 'actions', 'confirmation', 'undo'],
      clientRole: this._options?.clientRole || '',
      userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : 'unknown',
    })
    this._send('client.auth', { token: this._options?.token || '', origin })
  }

  private _sendActionCatalog(): void {
    const actions: ActionDescriptor[] = Array.from(this._actions.values()).map(a => ({
      name: a.name, description: a.description, inputSchema: a.inputSchema, riskLevel: a.riskLevel,
      outputSchema: a.outputSchema || {}, timeout: a.timeout,
    }))
    this._send('action.catalog', { actions })
  }

  private _startHeartbeat(intervalMs: number): void {
    this._stopHeartbeat()
    this._heartbeatTimer = setInterval(() => this._send('heartbeat', {}), intervalMs)
  }

  private _stopHeartbeat(): void {
    if (this._heartbeatTimer) { clearInterval(this._heartbeatTimer); this._heartbeatTimer = null }
  }

  private _scheduleReconnect(): void {
    const opts = this._options?.reconnect
    const baseDelay = opts?.baseDelayMs || 1000
    const maxDelay = opts?.maxDelayMs || 30000
    const delay = Math.min(baseDelay * Math.pow(2, this._reconnectAttempts), maxDelay)
    this._reconnectAttempts++
    this._reconnectTimer = setTimeout(() => {
      if (this._options) this.connect(this._options).catch(() => {})
    }, delay)
  }

  private _handleMessage(data: any): void {
    let msg: MessageEnvelope
    try { msg = JSON.parse(data) } catch (_) { return }
    if (!msg || typeof msg !== 'object') return

    this._messageCbs.forEach(cb => { try { cb(msg) } catch (_) {} })
    switch (msg.type) {
      case 'connected':
      case 'server.hello':
      case 'client.ready':
        if (msg.type === 'connected') this._undoResultAck = msg.runtime?.undo_result_ack === true
        this._sessionId = msg.payload?.sessionId || msg.sessionId || ''
        this._sendActionCatalog()
        break
      case 'action.invoke':
        if (typeof msg.payload.actionName === 'string' && msg.payload.actionName.startsWith('undo.')) {
          this._handleActionUndo({ ...msg.payload, actionName: msg.payload.actionName.slice(5) }, msg.requestId || '')
        } else {
          this._handleActionInvoke(msg.payload as ActionInvokePayload, msg.requestId || '')
        }
        break
      case 'task.undo':
        this._handleActionUndo(msg.payload)
        break
      case 'task.undo.ack':
        if (!this._undoResultAck) this._handleActionUndo(msg.payload)
        break
      case 'confirmation.request':
        this._confirmCbs.forEach(cb => { try { cb(msg.payload as ConfirmationRequestPayload) } catch (_) {} })
        break
      case 'task.status':
        this._stateCbs.forEach(cb => {
          try { cb(msg.payload.state as TaskState, msg.payload.taskId, msg.payload) } catch (_) {}
        })
        break
      case 'task.error':
        this._errorCbs.forEach(cb => {
          try { cb({ errorCode: msg.payload.errorCode, errorMessage: msg.payload.errorMessage, taskId: msg.payload.taskId }) } catch (_) {}
        })
        break
      case 'task.graph':
        this._taskGraphCbs.forEach(cb => {
          try { cb(msg.payload) } catch (_) {}
        })
        break
      case 'heartbeat':
        break
    }
  }

  private async _handleActionInvoke(
    payload: ActionInvokePayload, invokeRequestId: string = ''
  ): Promise<void> {
    const { taskId, actionName, arguments: args, undoToken } = payload
    const lifecycle = {
      conversationId: payload.conversationId || this._conversationId,
      rootTaskId: payload.rootTaskId || taskId,
      parentTaskId: payload.parentTaskId || null,
      revision: payload.revision || 1,
    }
    const action = this._actions.get(actionName)
    if (!action) {
      this.reportTaskResult(taskId, { success: false, summary: '', error: 'ACTION_NOT_FOUND', errorCode: 'ACTION_NOT_FOUND' }, actionName, invokeRequestId, lifecycle)
      return
    }

    // 参数Schema校验
    const { valid, errors } = validateSchema(args, action.inputSchema)
    if (!valid) {
      this.reportTaskResult(taskId, { success: false, summary: errors.join(', '), error: 'SCHEMA_INVALID', errorCode: 'SCHEMA_INVALID' }, actionName, invokeRequestId, lifecycle)
      return
    }

    // 执行动作（execute函数在网页内存中运行）
    const startTime = Date.now()
    try {
      const execution = Promise.resolve(action.execute(args, { taskId, sessionId: this._sessionId, undoToken }))
      const result = action.timeout
        ? await Promise.race([
          execution,
          new Promise<ActionResult>((_, reject) => setTimeout(() => reject(Object.assign(new Error('Action timed out'), { code: 'ACTION_TIMEOUT' })), action.timeout)),
        ])
        : await execution
      const renderDurationMs = result.renderDurationMs || (Date.now() - startTime)
      this.reportTaskResult(taskId, { ...result, renderDurationMs }, actionName, invokeRequestId, lifecycle)
    } catch (e: any) {
      const code = e?.code || 'ACTION_FAILED'
      this.reportTaskResult(taskId, { success: false, summary: e?.message || 'Execution failed', error: code, errorCode: code }, actionName, invokeRequestId, lifecycle)
    }
  }

  private async _handleActionUndo(payload: Record<string, any>, invokeRequestId = ''): Promise<void> {
    const report = (result: ActionResult) => this.reportTaskResult(payload.taskId, result,
      invokeRequestId ? `undo.${payload.actionName}` : payload.actionName, invokeRequestId, payload)
    const action = this._actions.get(payload.actionName)
    if (!action || typeof action.undo !== 'function') {
      report({ success: false, error: 'UNDO_UNAVAILABLE', errorCode: 'UNDO_UNAVAILABLE' })
      return
    }
    try {
      await action.undo({ taskId: payload.taskId, sessionId: this._sessionId, undoToken: payload.undoToken || null })
      if (invokeRequestId) report({ success: true })
    } catch (e: any) {
      const code = e?.code || 'RESTORE_FAILED'
      if (invokeRequestId) report({ success: false, errorCode: code, error: code })
      this._errorCbs.forEach(cb => {
        try { cb({ errorCode: code, errorMessage: e?.message || 'Undo failed', taskId: payload.taskId }) } catch (_) {}
      })
    }
  }
}
