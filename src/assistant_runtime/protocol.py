"""
统一消息协议 - Pydantic 模型定义

所有消息共用 MessageEnvelope 信封，payload 根据 type 路由到具体模型。
TypeScript 和 Python 定义保持一致。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional, Union
from pydantic import BaseModel, Field, field_validator


# ── 协议常量 ──────────────────────────────────────────────

from .protocol_version import PROTOCOL_VERSION


class MessageType(str, Enum):
    """所有消息类型"""
    # 连接生命周期
    CLIENT_HELLO = "client.hello"
    CLIENT_AUTH = "client.auth"
    CLIENT_READY = "client.ready"
    HEARTBEAT = "heartbeat"

    # 动作目录
    ACTION_CATALOG = "action.catalog"
    ACTION_CATALOG_ACK = "action.catalog.ack"

    # 上下文
    CONTEXT_UPDATE = "context.update"
    POINTER_UPDATE = "pointer.update"

    # 语音
    SPEECH_TRANSCRIPT = "speech.transcript"

    # 意图
    INTENT_RESOLVED = "intent.resolved"

    # 确认
    CONFIRMATION_REQUEST = "confirmation.request"
    CONFIRMATION_RESPONSE = "confirmation.response"

    # 动作执行
    ACTION_INVOKE = "action.invoke"
    ACTION_RESULT = "action.result"

    # 任务管理
    TASK_STATUS = "task.status"
    TASK_CANCEL = "task.cancel"
    TASK_CORRECT = "task.correct"
    TASK_UNDO = "task.undo"
    TASK_UNDO_ACK = "task.undo.ack"
    TASK_ERROR = "task.error"
    TASK_GRAPH_SYNC = "task.graph.sync"
    TASK_GRAPH = "task.graph"


class ErrorCode(str, Enum):
    """统一错误码"""
    AUTH_FAILED = "AUTH_FAILED"
    ORIGIN_DENIED = "ORIGIN_DENIED"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    SEQ_DUPLICATE = "SEQ_DUPLICATE"
    SEQ_OUT_OF_ORDER = "SEQ_OUT_OF_ORDER"
    TIMESTAMP_EXPIRED = "TIMESTAMP_EXPIRED"
    REQUEST_REPLAY = "REQUEST_REPLAY"
    CORRELATION_MISMATCH = "CORRELATION_MISMATCH"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    ACTION_NOT_FOUND = "ACTION_NOT_FOUND"
    ACTION_FORBIDDEN = "ACTION_FORBIDDEN"
    PARAM_INVALID = "PARAM_INVALID"
    ACTION_TIMEOUT = "ACTION_TIMEOUT"
    ACTION_FAILED = "ACTION_FAILED"
    TASK_NOT_FOUND = "TASK_NOT_FOUND"
    TASK_STATE_INVALID = "TASK_STATE_INVALID"
    FUSION_NO_TARGET = "FUSION_NO_TARGET"
    FUSION_WINDOW_EXPIRED = "FUSION_WINDOW_EXPIRED"
    UNDO_UNAVAILABLE = "UNDO_UNAVAILABLE"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMATION_EXPIRED = "CONFIRMATION_EXPIRED"
    INTENT_NOT_ACTIONABLE = "INTENT_NOT_ACTIONABLE"
    INTENT_RESOLUTION_FAILED = "INTENT_RESOLUTION_FAILED"


class RiskLevel(str, Enum):
    """动作风险等级"""
    READ = "read"
    WRITE = "write"
    CRITICAL = "critical"


class TaskState(str, Enum):
    """任务状态"""
    IDLE = "IDLE"
    LISTENING = "LISTENING"
    UNDERSTANDING = "UNDERSTANDING"
    CONFIRMING = "CONFIRMING"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    ERROR = "ERROR"


# ── 合法状态转换 ──────────────────────────────────────────

VALID_TASK_TRANSITIONS: Dict[TaskState, List[TaskState]] = {
    TaskState.IDLE: [TaskState.LISTENING],
    TaskState.LISTENING: [TaskState.UNDERSTANDING, TaskState.IDLE, TaskState.CANCELLED, TaskState.ERROR],
    TaskState.UNDERSTANDING: [TaskState.CONFIRMING, TaskState.EXECUTING, TaskState.IDLE, TaskState.CANCELLED, TaskState.ERROR],
    TaskState.CONFIRMING: [TaskState.EXECUTING, TaskState.CANCELLED, TaskState.IDLE, TaskState.ERROR],
    TaskState.EXECUTING: [TaskState.COMPLETED, TaskState.ERROR, TaskState.CANCELLED],
    TaskState.COMPLETED: [],
    TaskState.CANCELLED: [],
    TaskState.ERROR: [],
}


# ── 消息信封 ──────────────────────────────────────────────

class MessageEnvelope(BaseModel):
    """所有消息的公共信封"""
    version: str = Field(default=PROTOCOL_VERSION)
    type: MessageType
    requestId: str
    correlationId: str = ""
    conversationId: str = ""
    idempotencyKey: str = ""
    sessionId: str
    clientId: str
    seq: int = Field(ge=0)
    timestamp: int = Field(ge=0)  # Unix毫秒
    payload: Dict[str, Any] = Field(default_factory=dict)


# ── Payload 模型 ──────────────────────────────────────────

class ClientHelloPayload(BaseModel):
    clientVersion: str
    capabilities: List[str] = Field(default_factory=list)
    userAgent: str = ""


class ClientAuthPayload(BaseModel):
    token: str
    origin: str


class ClientReadyPayload(BaseModel):
    sessionId: str
    serverVersion: str
    fusionWindowMs: int = 1500
    heartbeatIntervalMs: int = 5000


class ActionDescriptor(BaseModel):
    """动作描述（发送给后端的元数据，不含execute函数）"""
    name: str
    description: str
    inputSchema: Dict[str, Any]
    riskLevel: RiskLevel = RiskLevel.READ


class ActionCatalogPayload(BaseModel):
    actions: List[ActionDescriptor]


class ContextUpdatePayload(BaseModel):
    pageId: str = ""
    route: str = ""
    openPanels: List[str] = Field(default_factory=list)
    selectedObject: Optional[Dict[str, Any]] = None
    mapRange: Optional[Dict[str, float]] = None
    layers: List[str] = Field(default_factory=list)
    availableActions: List[str] = Field(default_factory=list)


class PointerUpdatePayload(BaseModel):
    objectId: str = ""
    objectType: str = ""
    displayName: str = ""
    confidence: float = Field(ge=0.0, le=1.0)
    screenX: float = 0.0
    screenY: float = 0.0
    timestamp: int = 0
    candidates: List[Dict[str, Any]] = Field(default_factory=list)


class SpeechTranscriptPayload(BaseModel):
    # Additive native streaming metadata. Existing clients need no new fields.
    event: Optional[str] = None
    streamSessionId: Optional[str] = None
    utteranceId: Optional[str] = None
    sequence: Optional[int] = Field(default=None, ge=1)
    audioTimeSeconds: Optional[float] = Field(default=None, ge=0)
    text: str
    isFinal: bool = True
    language: str = "zh"


class IntentResolvedPayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    intent: str
    resolvedTarget: Optional[Dict[str, Any]] = None
    arguments: Dict[str, Any] = Field(default_factory=dict)
    confidence: float = 0.0


class ConfirmationRequestPayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    actionName: str
    humanReadableSummary: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    riskLevel: RiskLevel
    expiresAt: int  # Unix毫秒


class ConfirmationResponsePayload(BaseModel):
    taskId: str
    accepted: bool


class ActionInvokePayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    idempotencyKey: str = ""
    actionName: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    undoToken: Optional[str] = None


class ActionResultPayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    actionName: str = ""
    success: bool
    summary: str = ""
    renderDurationMs: int = 0
    error: Optional[str] = None
    errorCode: Optional[str] = None
    output: Optional[Dict[str, Any]] = None
    undoToken: Optional[str] = None


class TaskStatusPayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    state: TaskState
    previousState: Optional[TaskState] = None
    updatedAt: int = 0


class TaskCancelPayload(BaseModel):
    taskId: str
    reason: str = "user_cancelled"


class TaskCorrectPayload(BaseModel):
    taskId: str
    reason: str = "user_corrected"


class TaskUndoPayload(BaseModel):
    taskId: str
    reason: str = "user_undo"


class TaskErrorPayload(BaseModel):
    taskId: str
    conversationId: str = ""
    rootTaskId: str = ""
    parentTaskId: Optional[str] = None
    revision: int = Field(default=1, ge=1)
    errorCode: ErrorCode
    errorMessage: str
    recoverable: bool = True


class HeartbeatPayload(BaseModel):
    pass


# ── 消息工厂 ──────────────────────────────────────────────

def make_message(
    msg_type: MessageType,
    request_id: str,
    session_id: str,
    client_id: str,
    seq: int,
    payload: Optional[Dict[str, Any]] = None,
    timestamp: Optional[int] = None,
    correlation_id: str = "",
    conversation_id: str = "",
    idempotency_key: str = "",
) -> MessageEnvelope:
    """创建消息信封"""
    import time
    return MessageEnvelope(
        type=msg_type,
        requestId=request_id,
        correlationId=correlation_id,
        conversationId=conversation_id,
        idempotencyKey=idempotency_key,
        sessionId=session_id,
        clientId=client_id,
        seq=seq,
        timestamp=timestamp or int(time.time() * 1000),
        payload=payload or {},
    )


# ── Payload 路由表 ────────────────────────────────────────

PAYLOAD_MODELS: Dict[MessageType, type[BaseModel]] = {
    MessageType.CLIENT_HELLO: ClientHelloPayload,
    MessageType.CLIENT_AUTH: ClientAuthPayload,
    MessageType.CLIENT_READY: ClientReadyPayload,
    MessageType.ACTION_CATALOG: ActionCatalogPayload,
    MessageType.CONTEXT_UPDATE: ContextUpdatePayload,
    MessageType.POINTER_UPDATE: PointerUpdatePayload,
    MessageType.SPEECH_TRANSCRIPT: SpeechTranscriptPayload,
    MessageType.INTENT_RESOLVED: IntentResolvedPayload,
    MessageType.CONFIRMATION_REQUEST: ConfirmationRequestPayload,
    MessageType.CONFIRMATION_RESPONSE: ConfirmationResponsePayload,
    MessageType.ACTION_INVOKE: ActionInvokePayload,
    MessageType.ACTION_RESULT: ActionResultPayload,
    MessageType.TASK_STATUS: TaskStatusPayload,
    MessageType.TASK_CANCEL: TaskCancelPayload,
    MessageType.TASK_CORRECT: TaskCorrectPayload,
    MessageType.TASK_UNDO: TaskUndoPayload,
    MessageType.TASK_UNDO_ACK: TaskUndoPayload,
    MessageType.TASK_ERROR: TaskErrorPayload,
    MessageType.HEARTBEAT: HeartbeatPayload,
}


def validate_payload(msg: MessageEnvelope) -> Optional[BaseModel]:
    """根据消息类型校验 payload，返回具体的 payload 模型实例"""
    model_cls = PAYLOAD_MODELS.get(msg.type)
    if model_cls is None:
        return None
    return model_cls(**msg.payload)


def validate_schema(args: dict, schema: dict) -> tuple[bool, list]:
    """Validate the Draft 2020-12 subset used by the frozen contracts."""
    import re

    errors: list[str] = []
    root_schema = schema or {}

    def resolve_ref(ref: str):
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return None
        value: Any = root_schema
        for raw_segment in ref[2:].split("/"):
            segment = raw_segment.replace("~1", "/").replace("~0", "~")
            if not isinstance(value, dict) or segment not in value:
                return None
            value = value[segment]
        return value

    def type_matches(value: Any, expected: str) -> bool:
        if expected == "null":
            return value is None
        if expected == "array":
            return isinstance(value, list)
        if expected == "object":
            return isinstance(value, dict)
        if expected == "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        if expected == "number":
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if expected == "boolean":
            return isinstance(value, bool)
        if expected == "string":
            return isinstance(value, str)
        return False

    def validate(value: Any, rule: dict, path: str, output: list[str]) -> None:
        if not isinstance(rule, dict):
            return
        if rule.get("$ref"):
            resolved = resolve_ref(rule["$ref"])
            if resolved is None:
                output.append(f"{path}: unresolved schema reference {rule['$ref']}")
            else:
                validate(value, resolved, path, output)
            return
        if isinstance(rule.get("oneOf"), list):
            matches = 0
            for candidate in rule["oneOf"]:
                candidate_errors: list[str] = []
                validate(value, candidate, path, candidate_errors)
                if not candidate_errors:
                    matches += 1
            if matches != 1:
                output.append(f"{path}: expected exactly one matching schema")
            return
        if "const" in rule and value != rule["const"]:
            output.append(f"{path}: expected constant {rule['const']!r}")
            return
        if isinstance(rule.get("enum"), list) and value not in rule["enum"]:
            output.append(f"{path}: expected one of {rule['enum']}")
            return

        expected = rule.get("type")
        expected_types = expected if isinstance(expected, list) else ([expected] if expected else [])
        if expected_types and not any(type_matches(value, item) for item in expected_types):
            output.append(f"{path}: expected {' or '.join(expected_types)}")
            return

        if isinstance(value, str):
            if rule.get("minLength") is not None and len(value) < rule["minLength"]:
                output.append(f"{path}: too short")
            if rule.get("maxLength") is not None and len(value) > rule["maxLength"]:
                output.append(f"{path}: too long")
            if rule.get("pattern") and re.search(rule["pattern"], value) is None:
                output.append(f"{path}: invalid format")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if rule.get("minimum") is not None and value < rule["minimum"]:
                output.append(f"{path}: must be >= {rule['minimum']}")
            if rule.get("maximum") is not None and value > rule["maximum"]:
                output.append(f"{path}: must be <= {rule['maximum']}")
        if isinstance(value, list):
            if rule.get("minItems") is not None and len(value) < rule["minItems"]:
                output.append(f"{path}: too few items")
            if rule.get("maxItems") is not None and len(value) > rule["maxItems"]:
                output.append(f"{path}: too many items")
            if rule.get("items"):
                for index, item in enumerate(value):
                    validate(item, rule["items"], f"{path}[{index}]", output)
        if isinstance(value, dict):
            properties = rule.get("properties") or {}
            for required in rule.get("required") or []:
                if required not in value:
                    output.append(f"Missing required field: {required} ({path})")
            for key, child_rule in properties.items():
                if key in value:
                    validate(value[key], child_rule, f"{path}.{key}", output)
            if rule.get("additionalProperties") is False:
                for key in value:
                    if key not in properties:
                        output.append(f"Unexpected property: {path}.{key}")

    validate(args, root_schema, "$", errors)
    return not errors, errors
