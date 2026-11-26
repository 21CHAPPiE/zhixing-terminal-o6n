"""
AssistantRuntimeServer - 助手运行时WebSocket服务

整合所有模块，提供统一的WebSocket接口。
独立于现有 LocalWSServer (8770)，使用端口 8780。
"""

from __future__ import annotations

import os
import sys
import json
import time
import asyncio
import logging
import secrets
import threading
from typing import Any, Dict, Optional, Set
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

try:
    import websockets
    from websockets.server import WebSocketServerProtocol
    WS_AVAILABLE = True
except ImportError:
    WS_AVAILABLE = False
    WebSocketServerProtocol = None

from .protocol import (
    PROTOCOL_VERSION, MessageType, MessageEnvelope, RiskLevel, TaskState,
    ErrorCode, make_message, validate_payload,
    ActionDescriptor, ActionCatalogPayload, ContextUpdatePayload,
    PointerUpdatePayload, SpeechTranscriptPayload,
    ConfirmationRequestPayload, ConfirmationResponsePayload,
    ActionInvokePayload, ActionResultPayload, TaskStatusPayload,
    TaskErrorPayload, VALID_TASK_TRANSITIONS,
)
from .session_manager import SessionManager
from .client_registry import ClientRegistry
from .action_catalog import ActionCatalog
from .context_store import ContextStore
from .fusion import MultimodalFusionEngine
from .task_manager import TaskManager
from .confirmation import ConfirmationManager
from .undo import UndoManager
from .security import SecurityManager
from .metrics import MetricsCollector

# 意图到动作的映射规则（简单确定性匹配）
INTENT_ACTION_MAP = {
    "分析": ("flood.showRange", {"hours": 6}),
    "淹没": ("flood.showRange", {"hours": 6}),
    "风险": ("flood.showRange", {"hours": 6}),
}


class AssistantRuntimeServer:
    """助手运行时WebSocket服务"""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8780,
        allowed_origins: Optional[Set[str]] = None,
        allow_lan: bool = False,
        fusion_window_ms: float = 1500,
        critical_enabled: bool = False,
    ):
        self.host = host
        self.port = port

        # 安全管理器
        self.security = SecurityManager(
            allowed_origins=allowed_origins,
            allow_lan=allow_lan,
        )
        # 如果allow_lan，覆盖host
        if allow_lan:
            self.host = "0.0.0.0"

        # 核心模块
        self.session_mgr = SessionManager()
        self.client_registry = ClientRegistry()
        self.action_catalog = ActionCatalog()
        self.context_store = ContextStore()
        self.fusion_engine = MultimodalFusionEngine(self.context_store, fusion_window_ms)
        self.task_mgr = TaskManager()
        self.confirmation_mgr = ConfirmationManager()
        self.undo_mgr = UndoManager()
        self.metrics = MetricsCollector()
        self._critical_enabled = critical_enabled

        # WebSocket
        self._clients: Dict[str, WebSocketServerProtocol] = {}  # client_id -> ws
        self._server = None
        self._loop = None
        self._thread = None
        self._running = False

    @property
    def session_token(self) -> str:
        """获取当前session token（用于客户端连接）"""
        return self.security.session_token

    def start(self) -> bool:
        """在后台线程启动服务"""
        if not WS_AVAILABLE:
            logger.error("websockets not installed")
            return False
        if self._running:
            return True

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._running = True
        self._thread.start()

        logger.info(f"AssistantRuntimeServer starting on ws://{self.host}:{self.port}")
        logger.info(f"  Session token: {self.session_token}")
        return True

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except RuntimeError:
            pass
        finally:
            self._loop.close()

    async def _serve(self):
        self._server = await websockets.serve(
            self._handler, self.host, self.port,
            max_size=2 * 1024 * 1024,
            ping_interval=20, ping_timeout=10,
        )
        logger.info(f"✅ AssistantRuntimeServer ready: ws://{self.host}:{self.port}")
        await self._server.wait_closed()

    async def _handler(self, ws: WebSocketServerProtocol):
        """处理WebSocket连接"""
        # 认证
        query = parse_qs(urlparse(getattr(ws, 'path', '') or '').query)
        supplied_token = str((query.get('token') or [''])[0])
        origin = str((query.get('origin') or [''])[0])
        client_id = str((query.get('clientId') or [''])[0])

        if not self.security.check_token(supplied_token):
            self.security.log_auth_failure("invalid_token", client_id)
            await ws.close(code=1008, reason="invalid_token")
            return

        if not self.security.check_origin(origin):
            self.security.log_auth_failure("origin_not_allowed", f"{origin} ({client_id})")
            await ws.close(code=1008, reason="origin_not_allowed")
            return

        if not client_id:
            client_id = f"client-{secrets.token_hex(6)}"

        # 创建会话
        session = self.session_mgr.create_session(client_id)
        self.client_registry.register(client_id, session.session_id, origin)
        self._clients[client_id] = ws

        logger.info(f"Client connected: {client_id} (session={session.session_id})")

        # 发送 client.ready
        await self._send_to_client(client_id, MessageType.CLIENT_READY, {
            "sessionId": session.session_id,
            "serverVersion": PROTOCOL_VERSION,
            "fusionWindowMs": int(self.fusion_engine.fusion_window_ms),
            "heartbeatIntervalMs": 5000,
        })

        try:
            async for raw_msg in ws:
                try:
                    msg = json.loads(raw_msg)
                    await self._handle_message(client_id, msg)
                except json.JSONDecodeError:
                    logger.warning(f"Invalid JSON from {client_id}")
                except Exception as e:
                    logger.exception(f"Error handling message from {client_id}: {e}")
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self._on_client_disconnect(client_id)

    def _on_client_disconnect(self, client_id: str):
        """客户端断开处理"""
        self._clients.pop(client_id, None)
        self.client_registry.unregister(client_id)
        self.action_catalog.unregister_client(client_id)
        self.context_store.remove_client(client_id)
        self.task_mgr.remove_client(client_id)
        self.undo_mgr.clear(client_id)
        logger.info(f"Client disconnected: {client_id}")

    async def _handle_message(self, client_id: str, data: dict):
        """处理客户端消息"""
        try:
            msg = MessageEnvelope(**data)
        except Exception as e:
            logger.warning(f"Invalid message envelope from {client_id}: {e}")
            return

        client_info = self.client_registry.get(client_id)
        if not client_info:
            return

        # seq校验
        seq_ok, seq_reason = self.security.check_seq(client_info.last_seq, msg.seq)
        if not seq_ok:
            self.metrics.record_message_duplicate()
            logger.warning(f"Seq check failed for {client_id}: {seq_reason}")
            return
        client_info.update_seq(msg.seq)

        # timestamp校验
        if not self.security.check_timestamp(msg.timestamp):
            self.metrics.record_message_expired()
            logger.warning(f"Expired message from {client_id}")
            return

        # requestId防重放
        if not self.security.check_request_id(client_info.seen_request_ids, msg.requestId):
            self.metrics.record_message_duplicate()
            logger.warning(f"Request replay detected from {client_id}: {msg.requestId}")
            return
        client_info.record_request_id(msg.requestId)

        # 心跳
        if msg.type == MessageType.HEARTBEAT:
            self.client_registry.heartbeat(client_id)
            return

        # 校验payload
        try:
            validate_payload(msg)
        except Exception as e:
            logger.warning(f"Payload validation failed for {msg.type}: {e}")
            await self._send_error(client_id, ErrorCode.SCHEMA_INVALID, str(e))
            return

        # 分发
        handler = {
            MessageType.ACTION_CATALOG: self._handle_action_catalog,
            MessageType.CONTEXT_UPDATE: self._handle_context_update,
            MessageType.POINTER_UPDATE: self._handle_pointer_update,
            MessageType.SPEECH_TRANSCRIPT: self._handle_speech_transcript,
            MessageType.CONFIRMATION_RESPONSE: self._handle_confirmation_response,
            MessageType.ACTION_RESULT: self._handle_action_result,
            MessageType.TASK_CANCEL: self._handle_task_cancel,
            MessageType.TASK_CORRECT: self._handle_task_correct,
            MessageType.TASK_UNDO: self._handle_task_undo,
        }.get(msg.type)

        if handler:
            await handler(client_id, msg)

    async def _handle_action_catalog(self, client_id: str, msg: MessageEnvelope):
        """处理动作目录上报"""
        payload = ActionCatalogPayload(**msg.payload)
        action_names = self.action_catalog.register_actions(
            client_id,
            [ActionDescriptor(**a.dict() if hasattr(a, 'dict') else a) for a in payload.actions],
        )
        self.client_registry.update_actions(client_id, action_names)
        await self._send_to_client(client_id, "action.catalog.ack", {
            "registeredCount": len(action_names),
        })

    async def _handle_context_update(self, client_id: str, msg: MessageEnvelope):
        """处理上下文更新"""
        self.context_store.update_context(client_id, msg.payload, msg.sessionId)

    async def _handle_pointer_update(self, client_id: str, msg: MessageEnvelope):
        """处理手势指向更新"""
        self.context_store.update_pointer(client_id, msg.payload, msg.sessionId)
        self.metrics.record_event("", "pointer_resolved")

    async def _handle_speech_transcript(self, client_id: str, msg: MessageEnvelope):
        """处理语音转写 - 触发融合"""
        self.context_store.update_speech(client_id, msg.payload, msg.sessionId)
        self.metrics.record_event("", "speech_received")

        text = msg.payload.get("text", "")
        if not text:
            return

        # 融合
        result = self.fusion_engine.fuse(client_id, text, msg.sessionId)

        # 控制命令
        if result.is_control:
            await self._handle_control_command(client_id, result.intent)
            return

        if not result.success:
            await self._send_error(client_id, ErrorCode(result.error_code), result.error_message)
            return

        # 创建任务
        session = self.session_mgr.get_session(
            self.client_registry.get(client_id).session_id
        )
        task = self.task_mgr.create_task(
            session_id=session.session_id if session else "",
            client_id=client_id,
            user_input=text,
        )
        self.metrics.start_task(task.task_id)
        self.metrics.record_event(task.task_id, "intent_resolved")

        # 意图到动作映射
        action_name, extra_args = self._resolve_intent(text)
        if not action_name:
            # 无法映射，通知前端
            await self._send_to_client(client_id, MessageType.INTENT_RESOLVED, {
                "taskId": task.task_id,
                "intent": text,
                "resolvedTarget": result.arguments if result.resolved_target else None,
                "arguments": {},
                "confidence": result.confidence,
            })
            return

        # 合并参数
        arguments = {**extra_args}
        if result.resolved_target:
            arguments["areaId"] = result.resolved_target.object_id

        task.selected_action = action_name
        task.arguments = arguments
        task.resolved_target = result.arguments if result.resolved_target else None

        # 检查动作是否注册
        if not self.action_catalog.is_action_registered(client_id, action_name):
            await self._send_error(client_id, ErrorCode.ACTION_NOT_FOUND,
                                   f"Action '{action_name}' not registered")
            self.task_mgr.set_error(task.task_id, ErrorCode.ACTION_NOT_FOUND, action_name)
            return

        # 获取风险等级
        action_desc = self.action_catalog.get_action(client_id, action_name)
        task.risk_level = action_desc.risk_level

        # 参数校验
        valid, errors = self.action_catalog.validate_arguments(client_id, action_name, arguments)
        if not valid:
            self.metrics.record_param_validation_failure()
            await self._send_error(client_id, ErrorCode.PARAM_INVALID, "; ".join(errors))
            self.task_mgr.set_error(task.task_id, ErrorCode.PARAM_INVALID, "; ".join(errors))
            return

        # 风险策略检查
        allowed, reason = self.action_catalog.check_risk_policy(
            client_id, action_name, self._critical_enabled
        )
        if not allowed:
            await self._send_error(client_id, ErrorCode.ACTION_FORBIDDEN,
                                   f"Action '{action_name}' is forbidden ({reason})")
            self.task_mgr.set_error(task.task_id, ErrorCode.ACTION_FORBIDDEN, reason)
            return

        # 确认流程
        if self.confirmation_mgr.needs_confirmation(task.risk_level):
            self.task_mgr.transition(task.task_id, TaskState.UNDERSTANDING)
            self.task_mgr.transition(task.task_id, TaskState.CONFIRMING)

            summary = self._build_summary(action_name, arguments, result.resolved_target)
            confirm_rec = self.confirmation_mgr.create_confirmation(
                task_id=task.task_id,
                action_name=action_name,
                summary=summary,
                arguments=arguments,
                risk_level=task.risk_level,
            )
            self.metrics.record_event(task.task_id, "confirmation_requested")

            await self._send_to_client(client_id, MessageType.CONFIRMATION_REQUEST, {
                "taskId": task.task_id,
                "actionName": action_name,
                "humanReadableSummary": summary,
                "arguments": arguments,
                "riskLevel": task.risk_level.value,
                "expiresAt": int(confirm_rec.expires_at * 1000),
            })
        else:
            # read动作直接执行
            await self._invoke_action(client_id, task.task_id, action_name, arguments)

    async def _handle_confirmation_response(self, client_id: str, msg: MessageEnvelope):
        """处理确认响应"""
        payload = ConfirmationResponsePayload(**msg.payload)
        task_id = payload.task_id

        record = self.confirmation_mgr.resolve_confirmation(task_id, payload.accepted)
        if not record:
            return

        task = self.task_mgr.get_task(task_id)
        if not task:
            return

        self.metrics.record_event(task_id, "confirmation_received")

        if payload.accepted:
            await self._invoke_action(client_id, task_id, task.selected_action, task.arguments)
        else:
            self.task_mgr.cancel_task(task_id, "confirmation_denied")
            await self._send_task_status(client_id, task_id, TaskState.CANCELLED)

    async def _invoke_action(self, client_id: str, task_id: str,
                             action_name: str, arguments: dict):
        """调用前端动作"""
        self.task_mgr.transition(task_id, TaskState.EXECUTING)

        # 生成undo token
        undo_token = self.undo_mgr.generate_token()

        self.metrics.record_event(task_id, "action_sent")
        self.metrics.record_action_invocation(action_name)

        await self._send_to_client(client_id, MessageType.ACTION_INVOKE, {
            "taskId": task_id,
            "actionName": action_name,
            "arguments": arguments,
            "undoToken": undo_token,
        })

    async def _handle_action_result(self, client_id: str, msg: MessageEnvelope):
        """处理动作执行结果"""
        payload = ActionResultPayload(**msg.payload)
        task_id = payload.task_id

        self.metrics.record_event(task_id, "action_completed", {
            "success": payload.success,
            "summary": payload.summary,
        })

        task = self.task_mgr.get_task(task_id)
        if not task:
            return

        if payload.success:
            # 注册undo
            if task.undo_available or True:  # 默认注册
                self.undo_mgr.register_undo(
                    client_id=client_id,
                    task_id=task_id,
                    action_name=task.selected_action,
                    risk_level=task.risk_level,
                    undo_token=msg.payload.get("undoToken", ""),
                )
            self.task_mgr.complete_task(task_id)
            await self._send_task_status(client_id, task_id, TaskState.COMPLETED)
        else:
            self.task_mgr.set_error(task_id, ErrorCode.ACTION_FAILED, payload.error or "unknown")
            await self._send_error(client_id, ErrorCode.ACTION_FAILED, payload.error or "unknown")

    async def _handle_task_cancel(self, client_id: str, msg: MessageEnvelope):
        """处理取消"""
        task_id = msg.payload.get("taskId", "")
        if self.task_mgr.cancel_task(task_id):
            self.metrics.record_cancel()
            self.confirmation_mgr.cancel(task_id)
            await self._send_task_status(client_id, task_id, TaskState.CANCELLED)

    async def _handle_task_correct(self, client_id: str, msg: MessageEnvelope):
        """处理纠错"""
        task_id = msg.payload.get("taskId", "")
        if self.task_mgr.correct_task(task_id):
            self.metrics.record_correct()
            await self._send_task_status(client_id, task_id, TaskState.UNDERSTANDING)

    async def _handle_task_undo(self, client_id: str, msg: MessageEnvelope):
        """处理撤销"""
        undo_record = self.undo_mgr.consume_undo(client_id)
        if undo_record:
            self.metrics.record_undo_success()
            # 通知前端执行undo
            await self._send_to_client(client_id, MessageType.ACTION_INVOKE, {
                "taskId": undo_record.task_id,
                "actionName": f"undo.{undo_record.action_name}",
                "arguments": {},
                "undoToken": undo_record.undo_token,
            })
        else:
            self.metrics.record_undo_failed()
            await self._send_error(client_id, ErrorCode.UNDO_UNAVAILABLE, "No undo available")

    async def _handle_control_command(self, client_id: str, command: str):
        """处理控制命令"""
        task = self.task_mgr.get_current_task(client_id)
        if not task:
            return

        if command == "cancel":
            await self._handle_task_cancel(client_id, type('', (), {'payload': {'taskId': task.task_id}})())
        elif command == "correct":
            await self._handle_task_correct(client_id, type('', (), {'payload': {'taskId': task.task_id}})())
        elif command == "undo":
            await self._handle_task_undo(client_id, type('', (), {'payload': {'taskId': task.task_id}})())

    def _resolve_intent(self, text: str) -> tuple[Optional[str], dict]:
        """简单意图到动作映射"""
        for keyword, (action, args) in INTENT_ACTION_MAP.items():
            if keyword in text:
                return action, args
        return None, {}

    def _build_summary(self, action_name: str, arguments: dict, target=None) -> str:
        """构建人类可读摘要"""
        area = arguments.get("areaId", "")
        hours = arguments.get("hours", "")
        if "flood.showRange" in action_name:
            return f"已选择{area or '该区域'}，是否调用洪水分析？"
        return f"即将执行 {action_name}"

    async def _send_to_client(self, client_id: str, msg_type: MessageType, payload: dict):
        """发送消息给客户端"""
        ws = self._clients.get(client_id)
        if not ws:
            return
        client_info = self.client_registry.get(client_id)
        seq = (client_info.last_seq + 1) if client_info else 0
        msg = make_message(
            msg_type=msg_type,
            request_id=f"srv-{secrets.token_hex(6)}",
            session_id=client_info.session_id if client_info else "",
            client_id=client_id,
            seq=seq,
            payload=payload,
        )
        try:
            await ws.send(msg.model_dump_json())
        except Exception as e:
            logger.warning(f"Failed to send to {client_id}: {e}")

    async def _send_error(self, client_id: str, error_code: ErrorCode, message: str):
        """发送错误"""
        await self._send_to_client(client_id, MessageType.TASK_ERROR, {
            "taskId": "",
            "errorCode": error_code.value,
            "errorMessage": message,
            "recoverable": True,
        })

    async def _send_task_status(self, client_id: str, task_id: str, state: TaskState):
        """发送任务状态"""
        await self._send_to_client(client_id, MessageType.TASK_STATUS, {
            "taskId": task_id,
            "state": state.value,
            "previousState": None,
            "updatedAt": int(time.time() * 1000),
        })

    def stop(self):
        """停止服务"""
        self._running = False
        if self._loop and self._loop.is_running():
            async def shutdown():
                for ws in self._clients.values():
                    try: await ws.close(code=1001, reason="server_shutdown")
                    except: pass
                self._clients.clear()
                if self._server:
                    self._server.close()
                    await self._server.wait_closed()
            try:
                future = asyncio.run_coroutine_threadsafe(shutdown(), self._loop)
                future.result(timeout=3)
            except:
                self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        logger.info("AssistantRuntimeServer stopped")


def create_server(
    port: int = 8780,
    allow_lan: bool = False,
    allowed_origins: Optional[Set[str]] = None,
) -> AssistantRuntimeServer:
    """创建助手运行时服务器实例"""
    return AssistantRuntimeServer(
        host="0.0.0.0" if allow_lan else "localhost",
        port=port,
        allow_lan=allow_lan,
        allowed_origins=allowed_origins,
    )
