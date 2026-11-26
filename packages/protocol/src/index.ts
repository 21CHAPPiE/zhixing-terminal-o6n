/**
 * 统一消息协议 - TypeScript 定义
 *
 * 与 Python (src/assistant_runtime/protocol.py) 保持一致。
 * 所有消息共用 MessageEnvelope 信封，payload 根据 type 路由到具体类型。
 */

// ── 协议常量 ──────────────────────────────────────────────

export const PROTOCOL_VERSION = '1.0.0'

export * from './actions'

// ── 枚举 ──────────────────────────────────────────────────

export type MessageType =
  | 'client.hello'
  | 'client.auth'
  | 'client.ready'
  | 'heartbeat'
  | 'action.catalog'
  | 'action.catalog.ack'
  | 'context.update'
  | 'pointer.update'
  | 'speech.transcript'
  | 'intent.resolved'
  | 'confirmation.request'
  | 'confirmation.response'
  | 'action.invoke'
  | 'action.result'
  | 'task.status'
  | 'task.cancel'
  | 'task.correct'
  | 'task.undo'
  | 'task.undo.ack'
  | 'task.error'

export type ErrorCode =
  | 'AUTH_FAILED'
  | 'ORIGIN_DENIED'
  | 'TOKEN_EXPIRED'
  | 'SEQ_DUPLICATE'
  | 'SEQ_OUT_OF_ORDER'
  | 'TIMESTAMP_EXPIRED'
  | 'REQUEST_REPLAY'
  | 'CORRELATION_MISMATCH'
  | 'SCHEMA_INVALID'
  | 'ACTION_NOT_FOUND'
  | 'ACTION_FORBIDDEN'
  | 'PARAM_INVALID'
  | 'ACTION_TIMEOUT'
  | 'ACTION_FAILED'
  | 'TASK_NOT_FOUND'
  | 'TASK_STATE_INVALID'
  | 'FUSION_NO_TARGET'
  | 'FUSION_WINDOW_EXPIRED'
  | 'UNDO_UNAVAILABLE'
  | 'CONFIRMATION_EXPIRED'
  | 'INTENT_NOT_ACTIONABLE'
  | 'INTENT_RESOLUTION_FAILED'

export type RiskLevel = 'read' | 'write' | 'critical'

export type TaskState =
  | 'IDLE'
  | 'LISTENING'
  | 'UNDERSTANDING'
  | 'CONFIRMING'
  | 'EXECUTING'
  | 'COMPLETED'
  | 'CANCELLED'
  | 'ERROR'

// ── 合法状态转换 ──────────────────────────────────────────

export const VALID_TASK_TRANSITIONS: Record<TaskState, TaskState[]> = {
  IDLE: ['LISTENING'],
  LISTENING: ['UNDERSTANDING', 'IDLE', 'CANCELLED', 'ERROR'],
  UNDERSTANDING: ['CONFIRMING', 'EXECUTING', 'IDLE', 'CANCELLED', 'ERROR'],
  CONFIRMING: ['EXECUTING', 'CANCELLED', 'IDLE', 'ERROR'],
  EXECUTING: ['COMPLETED', 'ERROR', 'CANCELLED'],
  COMPLETED: [],
  CANCELLED: [],
  ERROR: [],
}

// ── 消息信封 ──────────────────────────────────────────────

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
  timestamp: number // Unix毫秒
  payload: Record<string, any>
}

// ── Payload 类型 ──────────────────────────────────────────

export interface ClientHelloPayload {
  clientVersion: string
  capabilities: string[]
  clientRole?: string
  userAgent: string
}

export interface ClientAuthPayload {
  token: string
  origin: string
}

export interface ClientReadyPayload {
  sessionId: string
  serverVersion: string
  fusionWindowMs: number
  heartbeatIntervalMs: number
}

export interface ActionDescriptor {
  name: string
  description: string
  inputSchema: Record<string, any>
  outputSchema?: Record<string, any>
  riskLevel: RiskLevel
  timeout?: number
}

export interface ActionCatalogPayload {
  actions: ActionDescriptor[]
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
  candidates?: Array<{
    objectId: string
    objectType: string
    displayName: string
  }>
}

export interface SpeechTranscriptPayload {
  /** Optional native streaming metadata; only isFinal=true may execute. */
  event?: 'ready' | 'partial' | 'final' | 'speech_start' | 'speech_end' | 'error' | 'cancel' | 'reset'
  streamSessionId?: string
  utteranceId?: string
  sequence?: number
  audioTimeSeconds?: number
  text: string
  isFinal: boolean
  language: string
}

export interface IntentResolvedPayload {
  taskId: string
  intent: string
  resolvedTarget: Record<string, any> | null
  arguments: Record<string, any>
  confidence: number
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

export interface ConfirmationResponsePayload {
  taskId: string
  accepted: boolean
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

export interface ActionResultPayload {
  taskId: string
  conversationId?: string
  rootTaskId?: string
  parentTaskId?: string | null
  revision?: number
  actionName?: string
  success: boolean
  summary: string
  renderDurationMs: number
  error?: string
  errorCode?: string
  output?: Record<string, any> | null
  undoToken?: string | null
}

export interface TaskStatusPayload {
  taskId: string
  conversationId: string
  rootTaskId: string
  parentTaskId: string | null
  revision: number
  state: TaskState
  previousState: TaskState | null
  updatedAt: number
}

export interface TaskCancelPayload {
  taskId: string
  reason: string
}

export interface TaskCorrectPayload {
  taskId: string
  reason: string
}

export interface TaskUndoPayload {
  taskId: string
  reason: string
}

export interface TaskUndoAckPayload {
  taskId: string
  actionName: string
  undoToken: string | null
}

export interface TaskErrorPayload {
  taskId: string
  conversationId: string
  rootTaskId: string
  parentTaskId: string | null
  revision: number
  errorCode: ErrorCode
  errorMessage: string
  recoverable: boolean
}

export interface HeartbeatPayload {}

// ── 消息工厂 ──────────────────────────────────────────────

export function makeMessage(
  type: MessageType,
  requestId: string,
  sessionId: string,
  clientId: string,
  seq: number,
  payload: Record<string, any> = {},
  timestamp?: number,
  metadata: { correlationId?: string; conversationId?: string; idempotencyKey?: string } = {},
): MessageEnvelope {
  return {
    version: PROTOCOL_VERSION,
    type,
    requestId,
    correlationId: metadata.correlationId || '',
    conversationId: metadata.conversationId || '',
    idempotencyKey: metadata.idempotencyKey || '',
    sessionId,
    clientId,
    seq,
    timestamp: timestamp ?? Date.now(),
    payload,
  }
}

// ── 校验辅助 ──────────────────────────────────────────────

export function isValidTransition(from: TaskState, to: TaskState): boolean {
  const allowed = VALID_TASK_TRANSITIONS[from] || []
  return allowed.includes(to)
}

export function isMessageEnvelope(obj: any): obj is MessageEnvelope {
  return (
    obj != null &&
    typeof obj === 'object' &&
    typeof obj.version === 'string' &&
    typeof obj.type === 'string' &&
    typeof obj.requestId === 'string' &&
    typeof obj.sessionId === 'string' &&
    typeof obj.clientId === 'string' &&
    typeof obj.seq === 'number' &&
    typeof obj.timestamp === 'number' &&
    typeof obj.payload === 'object'
  )
}
