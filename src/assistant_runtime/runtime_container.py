"""Production assistant runtime embedded in the existing 8770 WebSocket server."""

from __future__ import annotations

import dataclasses
import logging
import json
import re
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import target_names

logger = logging.getLogger(__name__)


def _env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("true", "1", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _configured_fusion_window_ms(default: int = 1500) -> int:
    if os.getenv("COMPETITION_FUSION_WINDOW_MS") is not None:
        return _env_int("COMPETITION_FUSION_WINDOW_MS", default)
    try:
        import yaml

        root = Path(__file__).resolve().parents[2]
        path = Path(os.getenv("APP_CONFIG_PATH", str(root / "config.yaml")))
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return int((data.get("fusion") or {}).get("assistant_window_ms", default))
    except Exception:
        return default


COMPETITION_RUNTIME_ENABLED = _env_flag("COMPETITION_RUNTIME_ENABLED", True)


class ExecutionGate:
    """Idempotency gate for transcripts, action invokes, results and tasks."""

    def __init__(self) -> None:
        self._speech_requests: set[str] = set()
        self._request_tasks: Dict[str, str] = {}
        self._executed_invokes: Dict[str, Tuple[str, str]] = {}
        self._invoked_actions: set[Tuple[str, str]] = set()
        self._idempotency_keys: set[str] = set()
        self._invoke_requests: Dict[Tuple[str, str], str] = {}
        self._result_requests: set[str] = set()
        self._result_actions: set[Tuple[str, str]] = set()
        self._completed_tasks: set[str] = set()

    def allow_speech(self, request_id: str) -> bool:
        if not request_id:
            return True
        if request_id in self._speech_requests:
            return False
        self._speech_requests.add(request_id)
        return True

    def bind_task(self, request_id: str, task_id: str) -> None:
        if request_id:
            self._request_tasks[request_id] = task_id

    def task_for_request(self, request_id: str) -> str:
        return self._request_tasks.get(request_id, "")

    def allow_invoke(
        self,
        request_id: str,
        task_id: str,
        action_name: str = "",
        idempotency_key: str = "",
    ) -> bool:
        if task_id in self._completed_tasks:
            logger.warning("Completed task invoke blocked: %s", task_id)
            return False
        if request_id and request_id in self._executed_invokes:
            logger.warning("Duplicate invoke request blocked: %s", request_id)
            return False
        if idempotency_key and idempotency_key in self._idempotency_keys:
            logger.warning("Duplicate idempotency key blocked: %s", idempotency_key)
            return False
        action_key = (task_id, action_name) if action_name else None
        if action_key and action_key in self._invoked_actions:
            logger.warning("Duplicate task action blocked: %s/%s", task_id, action_name)
            return False
        if request_id:
            self._executed_invokes[request_id] = (task_id, action_name)
        if action_key:
            self._invoked_actions.add(action_key)
            self._invoke_requests[action_key] = request_id
        if idempotency_key:
            self._idempotency_keys.add(idempotency_key)
        return True

    def expected_correlation(self, task_id: str, action_name: str) -> str:
        return self._invoke_requests.get((task_id, action_name), "")

    def allow_result(self, request_id: str, task_id: str, action_name: str) -> bool:
        action_key = (task_id, action_name)
        if request_id and request_id in self._result_requests:
            return False
        if action_key in self._result_actions:
            return False
        if request_id:
            self._result_requests.add(request_id)
        self._result_actions.add(action_key)
        return True

    def was_invoked(self, task_id: str, action_name: str) -> bool:
        return (
            task_id in self._completed_tasks
            or (task_id, action_name) in self._invoked_actions
        )

    def has_action_invoke(self, task_id: str, action_name: str) -> bool:
        return (task_id, action_name) in self._invoked_actions

    def mark_completed(self, task_id: str) -> None:
        self._completed_tasks.add(task_id)

    def allow_complete(self, task_id: str) -> bool:
        """Backwards-compatible single-step completion API."""
        if task_id in self._completed_tasks:
            return False
        self.mark_completed(task_id)
        return True

    def is_executed(self, task_id: str) -> bool:
        return task_id in self._completed_tasks

    def clear(self, task_id: str = None) -> None:
        if task_id is None:
            self.__init__()
            return
        self._completed_tasks.discard(task_id)
        self._invoked_actions = {item for item in self._invoked_actions if item[0] != task_id}
        self._result_actions = {item for item in self._result_actions if item[0] != task_id}
        removed_keys = {
            key for key, value in self._invoke_requests.items() if key[0] == task_id
        }
        removed_request_ids = {self._invoke_requests[key] for key in removed_keys}
        self._invoke_requests = {
            key: value for key, value in self._invoke_requests.items() if key[0] != task_id
        }
        self._idempotency_keys = {
            key for key in self._idempotency_keys if not key.startswith(f"{task_id}:")
        }
        self._executed_invokes = {
            key: value for key, value in self._executed_invokes.items() if value[0] != task_id
        }
        self._request_tasks = {
            key: value for key, value in self._request_tasks.items() if value != task_id
        }
        for request_id in removed_request_ids:
            self._executed_invokes.pop(request_id, None)


class RuntimeContainer:
    """Single production owner for fusion, intent resolution and task dispatch."""

    def __init__(
        self,
        enabled: bool = None,
        fusion_window_ms: Optional[int] = None,
        confirmation_timeout_s: int = 30,
        intent_resolver: Any = None,
    ) -> None:
        self.enabled = enabled if enabled is not None else _env_flag(
            "COMPETITION_RUNTIME_ENABLED", True
        )
        self.fusion_window_ms = (
            fusion_window_ms
            if fusion_window_ms is not None
            else _configured_fusion_window_ms()
        )
        self.session_manager = None
        self.client_registry = None
        self.action_catalog = None
        self.context_store = None
        self.fusion_engine = None
        self.intent_resolver = None
        self.task_manager = None
        self.confirmation_manager = None
        self.undo_manager = None
        self.security_manager = None
        self.metrics_collector = None
        self.execution_gate = None
        self._confirmed_write_tasks: Dict[str, Tuple[str, str]] = {}
        self._action_providers_by_task: Dict[str, str] = {}
        self._undo_providers_by_task: Dict[str, str] = {}
        self._pending_undo: Dict[str, dict] = {}
        self._lifecycle_events: list[dict] = []
        self._started = False

        if self.enabled:
            self._init_modules(confirmation_timeout_s, intent_resolver)

    def _init_modules(self, confirmation_timeout_s: int, intent_resolver: Any) -> None:
        from .action_catalog import ActionCatalog
        from .client_registry import ClientRegistry
        from .confirmation import ConfirmationManager
        from .context_store import ContextStore
        from .fusion import MultimodalFusionEngine
        from .intent_resolver_adapter import IntentResolverAdapter
        from .metrics import MetricsCollector
        from .security import SecurityManager
        from .session_manager import SessionManager
        from .task_manager import TaskManager
        from .undo import UndoManager

        self.session_manager = SessionManager()
        self.client_registry = ClientRegistry()
        self.action_catalog = ActionCatalog()
        self.context_store = ContextStore()
        self.fusion_engine = MultimodalFusionEngine(
            self.context_store, fusion_window_ms=self.fusion_window_ms
        )
        self.intent_resolver = (
            intent_resolver
            if isinstance(intent_resolver, IntentResolverAdapter)
            else IntentResolverAdapter(resolver=intent_resolver)
        )
        self.task_manager = TaskManager()
        self.confirmation_manager = ConfirmationManager(timeout_s=confirmation_timeout_s)
        self.undo_manager = UndoManager()
        self.security_manager = SecurityManager()
        self.metrics_collector = MetricsCollector()
        self.execution_gate = ExecutionGate()

    @staticmethod
    def _new_request_id(prefix: str = "event") -> str:
        return f"{prefix}-{uuid.uuid4().hex}"

    @staticmethod
    def _task_fields(task: Any = None) -> dict:
        if task is None:
            return {
                "conversationId": "",
                "rootTaskId": "",
                "parentTaskId": None,
                "revision": 0,
            }
        return {
            "conversationId": task.conversation_id,
            "rootTaskId": task.root_task_id,
            "parentTaskId": task.parent_task_id,
            "revision": task.revision,
        }

    def _record_lifecycle(
        self,
        event: str,
        task: Any = None,
        *,
        request_id: str = "",
        correlation_id: str = "",
        action_name: str = "",
        state: str = "",
        conversation_id: str = "",
        requester_client_id: str = "",
        provider_client_id: str = "",
    ) -> dict:
        record = {
            "event": event,
            "conversation_id": conversation_id or getattr(task, "conversation_id", ""),
            "root_task_id": getattr(task, "root_task_id", ""),
            "task_id": getattr(task, "task_id", ""),
            "parent_task_id": getattr(task, "parent_task_id", None),
            "revision": getattr(task, "revision", 0),
            "request_id": request_id,
            "correlation_id": correlation_id,
            "action_name": action_name,
            "requester_client_id": requester_client_id,
            "provider_client_id": provider_client_id,
            "state": state or getattr(getattr(task, "current_state", None), "value", ""),
            "timestamp": int(time.time() * 1000),
        }
        self._lifecycle_events.append(record)
        if len(self._lifecycle_events) > 1000:
            del self._lifecycle_events[:-1000]
        logger.info("assistant_lifecycle %s", json.dumps(record, ensure_ascii=False, separators=(",", ":")))
        return record

    def get_lifecycle_events(self, conversation_id: str = "") -> list[dict]:
        events = list(self._lifecycle_events)
        if conversation_id:
            events = [item for item in events if item["conversation_id"] == conversation_id]
        return events

    def start(self) -> None:
        if self.enabled:
            self._started = True

    def stop(self) -> None:
        if not self.enabled:
            return
        self._started = False
        self.execution_gate.clear()
        self._confirmed_write_tasks.clear()
        self._action_providers_by_task.clear()
        self._undo_providers_by_task.clear()
        self._pending_undo.clear()

    def on_client_disconnect(self, client_id: str, session_id: str = "") -> None:
        """Cancel non-terminal work and discard session-scoped multimodal context."""
        if not self.enabled:
            return
        current = self.task_manager.get_current_task(client_id, session_id)
        if current:
            self.confirmation_manager.cancel(current.task_id)
            self._confirmed_write_tasks.pop(current.task_id, None)
        self.task_manager.remove_client(client_id, session_id)
        self.context_store.remove_client(client_id, session_id)
        self.action_catalog.unregister_client(client_id)
        self.client_registry.unregister(client_id)

    def on_gesture_data(self, payload: dict, client_id: str = "default") -> None:
        """Keep raw coordinates observable, never convert them to a business id."""
        if not self.enabled:
            return
        right = payload.get("right", {})
        self.context_store.update_pointer(client_id, {
            "objectId": "",
            "objectType": "",
            "displayName": "",
            "confidence": right.get("confidence", payload.get("confidence", 0.0)),
            "screenX": right.get("x", payload.get("screen_x", 0.5)),
            "screenY": right.get("y", payload.get("screen_y", 0.5)),
            "timestamp": payload.get("timestamp", int(time.time() * 1000)),
        })

    def on_speech_final(
        self,
        text: str,
        client_id: str = "default",
        is_final: bool = True,
        session_id: str = "",
    ) -> Optional[dict]:
        """Store and fuse a final transcript; interim text stays frontend-only."""
        if not self.enabled or not is_final or not text.strip():
            return None
        self.context_store.update_speech(client_id, {
            "text": text, "isFinal": True, "language": "zh"
        }, session_id)
        result = self.fusion_engine.fuse(client_id, text, session_id)
        return self._fusion_dict(result)

    @staticmethod
    def _fusion_dict(result: Any) -> dict:
        return {
            "success": result.success,
            "intent": result.intent,
            "is_control": result.is_control,
            "resolved_target": result.resolved_target,
            "arguments": result.arguments,
            "confidence": result.confidence,
            "needs_confirmation": result.needs_confirmation,
            "error_code": result.error_code,
            "error_message": result.error_message,
        }

    def handle_new_protocol_message(
        self, msg: dict, client_id: str = "default"
    ) -> Optional[dict]:
        if not self.enabled:
            return None
        msg_type = msg.get("type", "")
        payload = msg.get("payload") or {}
        session_id = str(msg.get("sessionId") or "")
        request_id = str(msg.get("requestId") or "")
        conversation_id = str(
            msg.get("conversationId") or payload.get("conversationId") or ""
        )

        if msg_type == "pointer.update":
            self.context_store.update_pointer(client_id, payload, session_id)
            self._record_lifecycle(
                "pointer.update",
                request_id=request_id,
                conversation_id=conversation_id,
            )
            return None
        if msg_type == "context.update":
            self.context_store.update_context(client_id, payload, session_id)
            return None
        if msg_type == "speech.transcript":
            return self._handle_speech_message(msg, client_id, session_id)
        if msg_type == "action.catalog":
            return self._register_catalog(client_id, payload)
        if msg_type == "confirmation.response":
            return self._handle_confirmation(client_id, payload, request_id)
        if msg_type == "task.cancel":
            return self._cancel_task(
                client_id, payload.get("taskId", ""), correlation_id=request_id
            )
        if msg_type == "task.correct":
            return self._correct_task(
                client_id,
                payload.get("taskId", ""),
                session_id,
                correlation_id=request_id,
                conversation_id=conversation_id,
            )
        if msg_type == "task.undo":
            return self._undo_last(
                client_id, payload.get("taskId", ""), correlation_id=request_id
            )
        if msg_type == "action.result":
            return self._handle_action_result(msg, client_id)
        if msg_type == "task.graph.sync":
            return self._handle_task_graph_sync(client_id, payload, request_id)
        if msg_type in ("client.hello", "client.auth"):
            return None
        if msg_type == "heartbeat":
            return {
                "type": "heartbeat.ack",
                "requestId": self._new_request_id("heartbeat"),
                "correlationId": request_id,
                "payload": {},
            }
        return self._error(
            "UNKNOWN_MESSAGE_TYPE",
            f"Unknown type: {msg_type}",
            correlation_id=request_id,
        )

    async def handle_new_protocol_message_async(
        self, msg: dict, client_id: str = "default"
    ) -> Optional[dict]:
        """Non-blocking production entry for LLM-backed final transcripts."""
        if msg.get("type") == "speech.transcript" and (msg.get("payload") or {}).get("isFinal", True):
            import asyncio

            return await asyncio.to_thread(self.handle_new_protocol_message, msg, client_id)
        return self.handle_new_protocol_message(msg, client_id)

    def _register_catalog(self, client_id: str, payload: dict) -> None:
        from .protocol import ActionDescriptor

        descriptors = []
        for item in payload.get("actions", []):
            try:
                descriptors.append(ActionDescriptor(**item))
            except Exception as exc:
                logger.warning("Invalid action descriptor: %s", exc)
        action_names = self.action_catalog.register_actions(client_id, descriptors)
        self.client_registry.update_actions(client_id, action_names)
        return None

    def _handle_speech_message(
        self, msg: dict, client_id: str, session_id: str
    ) -> Optional[dict]:
        payload = msg.get("payload") or {}
        if not payload.get("isFinal", True):
            return None
        text = str(payload.get("text") or "").strip()
        if not text:
            return None
        request_id = str(msg.get("requestId") or "")
        conversation_id = str(
            msg.get("conversationId") or payload.get("conversationId") or ""
        )
        if not self.execution_gate.allow_speech(request_id):
            return None
        self._record_lifecycle(
            "speech.transcript",
            request_id=request_id,
            conversation_id=conversation_id,
        )

        text = self._split_correction_while_confirming(
            client_id, session_id, text, request_id, conversation_id
        )
        fusion_data = self.on_speech_final(text, client_id, True, session_id)
        if not fusion_data:
            return None
        if fusion_data["is_control"]:
            return self._handle_control(
                client_id,
                session_id,
                fusion_data["intent"],
                request_id=request_id,
                conversation_id=conversation_id,
            )
        if not fusion_data["success"]:
            return self._error(
                fusion_data["error_code"] or "FUSION_NO_TARGET",
                f"{fusion_data['error_message']}，请重新选择目标",
                correlation_id=request_id,
            )

        current = self.task_manager.get_current_task(client_id, session_id)
        if (
            current
            and current.current_state == self._task_state("CONFIRMING")
            and not self.confirmation_manager.get_pending(current.task_id)
        ):
            # 超时的确认不再占住当前任务，新的一句话照常处理（后台清扫可能还没轮到它）。
            self._expire_confirmation(current.task_id, correlation_id=request_id)
            current = None
        if (
            current
            and current.user_input == text
            and not (
                current.current_state == self._task_state("UNDERSTANDING")
                and current.resolved_target is None
            )
        ):
            return self._current_task_response(current, correlation_id=request_id)
        reusable_task = None
        if current:
            if (
                current.current_state == self._task_state("UNDERSTANDING")
                and current.resolved_target is None
            ):
                reusable_task = current
            else:
                return self._error(
                    "TASK_STATE_INVALID",
                    "当前任务尚未结束，请先取消或纠正当前任务",
                    current.task_id,
                    correlation_id=request_id,
                )

        resolved_target = fusion_data["arguments"] if fusion_data["resolved_target"] else None
        page_context = self.context_store.get_snapshot(client_id, session_id)
        resolution = self.intent_resolver.resolve(text, {
            "resolvedTarget": resolved_target,
            "pageContext": page_context,
            "clientRole": page_context.get("clientRole", ""),
            "allowedActions": sorted(self.action_catalog.get_global_action_names()),
        })
        resolution, target_error = self._apply_target_name_fallback(
            text, resolution, resolved_target, page_context)
        if target_error:
            return self._error("TARGET_AMBIGUOUS", target_error, correlation_id=request_id)
        if not resolution.success:
            if resolution.chat_reply:
                return self._chat_reply_response(
                    resolution.chat_reply, conversation_id, correlation_id=request_id,
                    speech=resolution.speech, thought=resolution.thought,
                )
            return self._error(
                resolution.error_code, resolution.error_message,
                correlation_id=request_id,
            )

        action_name = resolution.action_name
        provider_client_id, provider_error = self._resolve_action_provider(action_name)
        if provider_error:
            return self._error(
                provider_error,
                self._provider_error_message(action_name, provider_error),
                correlation_id=request_id,
            )

        arguments = self._build_arguments(action_name, resolution.arguments, resolved_target)
        valid, errors = self.action_catalog.validate_arguments(
            provider_client_id, action_name, arguments
        )
        if not valid:
            return self._error(
                "SCHEMA_INVALID", "; ".join(errors), correlation_id=request_id
            )

        task = reusable_task or self.task_manager.create_task(
            session_id, client_id, text, conversation_id=conversation_id
        )
        if not reusable_task:
            self._record_lifecycle(
                "task.created", task, request_id=request_id, state="LISTENING"
            )
        task.user_input = text
        self.execution_gate.bind_task(request_id, task.task_id)
        task.resolved_intent = resolution.intent
        task.resolved_target = resolved_target
        task.selected_action = action_name
        task.arguments = arguments
        descriptor = self.action_catalog.get_action(provider_client_id, action_name)
        task.risk_level = descriptor.riskLevel
        self._action_providers_by_task[task.task_id] = provider_client_id
        if not reusable_task:
            self.task_manager.transition(task.task_id, self._task_state("UNDERSTANDING"))

        if self.confirmation_manager.needs_confirmation(task.risk_level) or fusion_data["needs_confirmation"]:
            self.task_manager.transition(task.task_id, self._task_state("CONFIRMING"))
            summary = self._confirmation_summary(task, fusion_data["needs_confirmation"])
            record = self.confirmation_manager.create_confirmation(
                task.task_id, action_name, summary, arguments, task.risk_level
            )
            response_id = self._new_request_id("confirmation")
            self._record_lifecycle(
                "confirmation.request",
                task,
                request_id=response_id,
                correlation_id=request_id,
                action_name=action_name,
                state="CONFIRMING",
            )
            return {
                "type": "confirmation.request",
                "requestId": response_id,
                "correlationId": request_id,
                "conversationId": task.conversation_id,
                "payload": {
                    "taskId": task.task_id,
                    **self._task_fields(task),
                    "actionName": action_name,
                    "humanReadableSummary": summary,
                    "arguments": arguments,
                    "riskLevel": task.risk_level.value,
                    "expiresAt": int(record.expires_at * 1000),
                },
            }
        return self._invoke_task(client_id, task, correlation_id=request_id)

    def _split_correction_while_confirming(
        self, client_id: str, session_id: str, text: str,
        request_id: str, conversation_id: str,
    ) -> str:
        """While a confirmation waits, "不对，<新请求>" cancels it (never executes) and
        returns <新请求> to be handled as a fresh request. Otherwise returns text unchanged."""
        from .fusion import split_correction_prefix

        current = self.task_manager.get_current_task(client_id, session_id)
        if not current or current.current_state != self._task_state("CONFIRMING"):
            return text
        rest = split_correction_prefix(text)
        if not rest:
            return text
        self.confirmation_manager.cancel(current.task_id)
        self._confirmed_write_tasks.pop(current.task_id, None)
        self.task_manager.cancel_task(current.task_id, "corrected_before_confirmation")
        self.execution_gate.mark_completed(current.task_id)
        self._record_lifecycle(
            "task.corrected", current, correlation_id=request_id,
            conversation_id=conversation_id, state="CANCELLED",
        )
        return rest

    _LOCATE_WORDS = re.compile(r"定位|跳转|跳到|飞到|选中|选择|查看|看看|看一下|打开|去|找到|显示|切换到")

    def _apply_target_name_fallback(self, text, resolution, resolved_target, page_context):
        """Speech typo fallback for object names (pinyin / edit distance, unique match only)."""
        targets = (page_context or {}).get("selectableTargets") or []
        if resolved_target or not targets:
            return resolution, None
        valid_ids = {str(t.get("objectId")) for t in targets}
        if resolution.success and resolution.action_name == "cesium.selectObject":
            supplied = (resolution.arguments or {}).get("target") or {}
            if isinstance(supplied, dict) and str(supplied.get("objectId", "")) in valid_ids:
                return resolution, None
            spoken = f"{text} {supplied.get('displayName', '') if isinstance(supplied, dict) else ''}"
        elif not resolution.success and self._LOCATE_WORDS.search(text or ""):
            spoken = text
        else:
            return resolution, None
        match, ambiguous = target_names.match_targets(spoken, targets)
        if ambiguous:
            names = "、".join(t.get("displayName", "") for t in ambiguous[:4])
            return resolution, f"有多个相近的对象：{names}，请说出完整名称或用手势指向选择"
        if not match:
            return resolution, None
        arguments = dict(resolution.arguments or {}) if resolution.success else {}
        arguments["target"] = target_names.object_reference(match)
        logger.info("target name fallback matched objectId=%s", match.get("objectId"))
        return dataclasses.replace(
            resolution, success=True, action_name="cesium.selectObject", arguments=arguments,
            confidence=max(float(resolution.confidence or 0.0), 0.8),
            error_code="", error_message="", chat_reply="", speech="", thought=resolution.thought,
        ), None

    def _build_arguments(
        self, action_name: str, supplied: dict, target: Optional[dict]
    ) -> dict:
        arguments = dict(supplied)
        if action_name == "flood.runAnalysis":
            if not target:
                return arguments
            arguments.update({
                "target": {
                    "objectId": target["objectId"],
                    "objectType": target["objectType"],
                    "displayName": target["displayName"],
                },
                "horizonHours": 6,
                "confirmationId": f"confirm-{uuid.uuid4().hex}",
                "analysisRequestId": f"analysis-{uuid.uuid4().hex}",
            })
        elif action_name == "cesium.selectObject" and target:
            arguments["target"] = target
        elif action_name == "ui.openPanel":
            arguments.setdefault("panelId", "flood-analysis")
        return arguments

    def _handle_confirmation(
        self, client_id: str, payload: dict, request_id: str = ""
    ) -> Optional[dict]:
        task_id = str(payload.get("taskId") or "")
        task = self.task_manager.get_task(task_id)
        if not task or task.client_id != client_id:
            return self._error(
                "CONFIRMATION_EXPIRED", "确认请求不存在或已过期", task_id,
                correlation_id=request_id,
            )
        record = self.confirmation_manager.resolve_confirmation(
            task_id, bool(payload.get("accepted", False))
        )
        if not record:
            self.task_manager.set_error(
                task_id,
                self._error_code("CONFIRMATION_EXPIRED"),
                "confirmation request missing or expired",
            )
            self.execution_gate.mark_completed(task_id)
            return self._error(
                "CONFIRMATION_EXPIRED", "确认请求不存在或已过期", task_id,
                correlation_id=request_id,
            )
        if not record.accepted:
            self.task_manager.cancel_task(task_id, "confirmation_denied")
            self.execution_gate.mark_completed(task_id)
            self._record_lifecycle(
                "confirmation.response", task, request_id=request_id,
                action_name=task.selected_action, state="CANCELLED",
            )
            return self._task_status(task, "CANCELLED", correlation_id=request_id)
        confirmed_arguments = json.dumps(record.arguments, sort_keys=True, separators=(",", ":"))
        current_arguments = json.dumps(task.arguments, sort_keys=True, separators=(",", ":"))
        if record.action_name != task.selected_action or confirmed_arguments != current_arguments:
            self.task_manager.set_error(
                task_id,
                self._error_code("CONFIRMATION_EXPIRED"),
                "confirmed action or arguments changed",
            )
            self.execution_gate.mark_completed(task_id)
            return self._error(
                "CONFIRMATION_EXPIRED", "确认后动作或参数已变更", task_id,
                correlation_id=request_id,
            )
        self._confirmed_write_tasks[task_id] = (record.action_name, confirmed_arguments)
        self._record_lifecycle(
            "confirmation.response", task, request_id=request_id,
            action_name=task.selected_action, state="CONFIRMING",
        )
        return self._invoke_task(client_id, task, correlation_id=request_id)

    def _invoke_task(
        self, client_id: str, task: Any, correlation_id: str = ""
    ) -> Optional[dict]:
        provider_client_id, provider_error = self._resolve_action_provider(
            task.selected_action
        )
        if provider_error:
            message = self._provider_error_message(task.selected_action, provider_error)
            self.task_manager.set_error(
                task.task_id, self._error_code(provider_error), message
            )
            response = self._error(
                provider_error, message, task.task_id, correlation_id=correlation_id
            )
            response["_targetClientId"] = task.client_id
            return response
        request_id = f"invoke-{uuid.uuid4().hex}"
        idempotency_key = f"{task.task_id}:{task.revision}:{task.selected_action}"
        decision = self.request_action_invoke(
            task.task_id, request_id, task.selected_action, task.arguments,
            provider_client_id,
            idempotency_key=idempotency_key,
        )
        if not decision["allowed"]:
            if decision.get("reason") == "duplicate_invoke":
                return None
            self.task_manager.set_error(
                task.task_id, self._error_code(decision.get("error_code", "ACTION_FAILED")),
                decision.get("reason", "action rejected"),
            )
            response = self._error(
                decision.get("error_code", "ACTION_FAILED"),
                decision.get("reason", "action rejected"), task.task_id,
                correlation_id=correlation_id,
            )
            response["_targetClientId"] = task.client_id
            return response
        self._action_providers_by_task[task.task_id] = provider_client_id
        if task.current_state != self._task_state("EXECUTING"):
            self.task_manager.transition(task.task_id, self._task_state("EXECUTING"))
        self._record_lifecycle(
            "action.invoke",
            task,
            request_id=request_id,
            correlation_id=correlation_id,
            action_name=task.selected_action,
            state="EXECUTING",
            requester_client_id=task.client_id,
            provider_client_id=provider_client_id,
        )
        logger.info(
            "assistant_action_route requester_client=%s resolved_action=%s provider_client=%s task_id=%s",
            task.client_id,
            task.selected_action,
            provider_client_id,
            task.task_id,
        )
        self.task_manager.record_evidence(task.task_id, "action.invoke", {
            "actionName": task.selected_action,
            "arguments": task.arguments,
        })
        return {
            "_targetClientId": provider_client_id,
            "type": "action.invoke",
            "requestId": request_id,
            "correlationId": correlation_id,
            "conversationId": task.conversation_id,
            "idempotencyKey": idempotency_key,
            "payload": {
                "taskId": task.task_id,
                **self._task_fields(task),
                "actionName": task.selected_action,
                "arguments": task.arguments,
                "idempotencyKey": idempotency_key,
            },
        }

    def _handle_action_result(self, msg: dict, client_id: str) -> Optional[dict]:
        payload = msg.get("payload") or {}
        if str(payload.get("actionName") or "").startswith("undo."):
            return self._handle_undo_result(msg, client_id)
        task_id = str(payload.get("taskId") or "")
        task = self.task_manager.get_task(task_id)
        if not task:
            return None
        expected_provider = self._action_providers_by_task.get(task_id, task.client_id)
        if expected_provider != client_id:
            logger.warning(
                "action.result rejected task_id=%s expected_provider=%s actual_client=%s",
                task_id,
                expected_provider,
                client_id,
            )
            return None
        if task.current_state in {
            self._task_state("COMPLETED"),
            self._task_state("CANCELLED"),
            self._task_state("ERROR"),
        }:
            return None
        action_name = str(payload.get("actionName") or task.selected_action)
        result_request_id = str(msg.get("requestId") or "")
        correlation_id = str(
            msg.get("correlationId") or payload.get("correlationId") or ""
        )
        expected_correlation = self.execution_gate.expected_correlation(
            task_id, action_name
        )
        if not expected_correlation or correlation_id != expected_correlation:
            self._record_lifecycle(
                "action.result.rejected",
                task,
                request_id=result_request_id,
                correlation_id=correlation_id,
                action_name=action_name,
            )
            return self._error(
                "CORRELATION_MISMATCH",
                "action.result correlationId does not match action.invoke requestId",
                task_id,
                correlation_id=result_request_id,
            )
        if not self.execution_gate.allow_result(
            result_request_id, task_id, action_name
        ):
            return None
        self._record_lifecycle(
            "action.result",
            task,
            request_id=result_request_id,
            correlation_id=correlation_id,
            action_name=action_name,
            requester_client_id=task.client_id,
            provider_client_id=client_id,
        )
        logger.info(
            "assistant_action_result requester_client=%s action=%s provider_client=%s task_id=%s",
            task.client_id,
            action_name,
            client_id,
            task_id,
        )
        self.task_manager.record_evidence(task_id, "action.result", payload)
        if not payload.get("success", False):
            self.task_manager.set_error(
                task_id, self._error_code("ACTION_FAILED"),
                str(payload.get("error") or "unknown action failure"),
            )
            self.execution_gate.mark_completed(task_id)
            response = self._error(
                "ACTION_FAILED", str(payload.get("error") or "unknown"), task_id,
                correlation_id=result_request_id,
            )
            response["_targetClientId"] = task.client_id
            self._action_providers_by_task.pop(task_id, None)
            return response

        if action_name == "flood.runAnalysis":
            output = payload.get("output") or {}
            analysis = output.get("analysis") if isinstance(output, dict) else None
            if not isinstance(analysis, dict):
                self.task_manager.set_error(
                    task_id, self._error_code("ACTION_FAILED"), "analysis output missing"
                )
                self.execution_gate.mark_completed(task_id)
                response = self._error(
                    "ACTION_FAILED", "真实分析接口未返回 analysis", task_id,
                    correlation_id=result_request_id,
                )
                response["_targetClientId"] = task.client_id
                self._action_providers_by_task.pop(task_id, None)
                return response
            task.selected_action = "flood.showRange"
            task.arguments = {"analysis": analysis}
            return self._invoke_task(
                task.client_id, task, correlation_id=result_request_id
            )

        undo_token = str(payload.get("undoToken") or "")
        if undo_token:
            descriptor = self.action_catalog.get_action(expected_provider, action_name)
            risk_level = descriptor.riskLevel if descriptor else task.risk_level
            previous_undo = self.undo_manager.get_undo(task.client_id)
            registered = self.undo_manager.register_undo(
                task.client_id,
                task_id,
                action_name,
                risk_level,
                undo_token,
                conversation_id=task.conversation_id,
                root_task_id=task.root_task_id,
                parent_task_id=task.parent_task_id,
                revision=task.revision,
            )
            if registered:
                if previous_undo:
                    self._undo_providers_by_task.pop(previous_undo.task_id, None)
                self.task_manager.set_undo_token(task_id, undo_token)
                self._undo_providers_by_task[task_id] = expected_provider
        self.task_manager.complete_task(task_id)
        self.execution_gate.mark_completed(task_id)
        response = self._task_status(
            task,
            "COMPLETED",
            correlation_id=result_request_id,
            result_payload=payload,
        )
        response["_targetClientId"] = task.client_id
        self._action_providers_by_task.pop(task_id, None)
        logger.info(
            "assistant_task_completed requester_client=%s action=%s provider_client=%s task_id=%s",
            task.client_id,
            action_name,
            client_id,
            task_id,
        )
        return response

    def _handle_control(
        self,
        client_id: str,
        session_id: str,
        command: str,
        *,
        request_id: str = "",
        conversation_id: str = "",
    ) -> Optional[dict]:
        task = self.task_manager.get_current_task(client_id, session_id)
        if command == "undo":
            return self._undo_last(
                client_id, task.task_id if task else "", correlation_id=request_id
            )
        if command == "cancel":
            return self._cancel_task(
                client_id, task.task_id if task else "", correlation_id=request_id
            )
        if command == "correct":
            if task is None:
                task = self.task_manager.get_latest_task(
                    client_id, session_id, conversation_id
                )
            return self._correct_task(
                client_id,
                task.task_id if task else "",
                session_id,
                correlation_id=request_id,
                conversation_id=conversation_id,
            )
        if command == "continue":
            if task and self.confirmation_manager.get_pending(task.task_id):
                return self._handle_confirmation(client_id, {
                    "taskId": task.task_id,
                    "accepted": True,
                }, request_id)
            if task and task.current_state == self._task_state("CONFIRMING"):
                # 确认已超时：给出终态答复，而不是一个永远"进行中"的 CONFIRMING 状态。
                expired = self._expire_confirmation(task.task_id, correlation_id=request_id)
                if expired:
                    return expired
            return self._current_task_response(
                task, correlation_id=request_id
            ) if task else None
        return None

    def expire_confirmations(self) -> list:
        """Time out pending confirmations and return one task.error per task for its client.

        Called periodically by the WebSocket server so the screen leaves the
        confirmation card by itself; an expired confirmation never executes.
        """
        if not self.enabled:
            return []
        responses = []
        for record in self.confirmation_manager.pop_expired():
            response = self._expire_confirmation(record.task_id)
            if response:
                responses.append(response)
        return responses

    def _expire_confirmation(self, task_id: str, correlation_id: str = "") -> Optional[dict]:
        task = self.task_manager.get_task(task_id)
        if not task or task.current_state != self._task_state("CONFIRMING"):
            return None
        self.confirmation_manager.cancel(task_id)
        self._confirmed_write_tasks.pop(task_id, None)
        self.task_manager.set_error(
            task_id, self._error_code("CONFIRMATION_EXPIRED"), "confirmation timed out"
        )
        self.execution_gate.mark_completed(task_id)
        seconds = int(round(self.confirmation_manager.timeout_s))
        response = self._error(
            "CONFIRMATION_EXPIRED",
            f"确认已超时（{seconds}秒内未确认），本次操作已取消、没有执行，请重新说出要做的事",
            task_id,
            correlation_id=correlation_id,
        )
        response["_targetClientId"] = task.client_id
        return response

    def _cancel_task(
        self, client_id: str, task_id: str, correlation_id: str = ""
    ) -> Optional[dict]:
        task = self.task_manager.get_task(task_id) if task_id else None
        if not task or task.client_id != client_id:
            return self._error(
                "TASK_NOT_FOUND", "没有可取消的任务", task_id,
                correlation_id=correlation_id,
            )
        self.confirmation_manager.cancel(task_id)
        self._confirmed_write_tasks.pop(task_id, None)
        self.task_manager.cancel_task(task_id)
        self.execution_gate.mark_completed(task_id)
        return self._task_status(task, "CANCELLED", correlation_id=correlation_id)

    def _correct_task(
        self,
        client_id: str,
        task_id: str,
        session_id: str,
        *,
        correlation_id: str = "",
        conversation_id: str = "",
    ) -> Optional[dict]:
        self.context_store.clear_pointer(client_id, session_id)
        task = self.task_manager.get_task(task_id) if task_id else None
        self._record_lifecycle(
            "pointer.clear",
            task,
            correlation_id=correlation_id,
            conversation_id=conversation_id,
        )
        if not task or task.client_id != client_id:
            return self._error(
                "FUSION_NO_TARGET", "请重新选择目标", task_id,
                correlation_id=correlation_id,
            )
        if task.current_state == self._task_state("COMPLETED"):
            revision_task = self.task_manager.create_revision(task.task_id, session_id)
            if revision_task is None:
                return self._error(
                    "TASK_STATE_INVALID",
                    "completed task revision could not be created",
                    task.task_id,
                    correlation_id=correlation_id,
                )
            self.task_manager.transition(
                revision_task.task_id, self._task_state("UNDERSTANDING")
            )
            self._record_lifecycle(
                "task.revision.created",
                revision_task,
                correlation_id=correlation_id,
                state="UNDERSTANDING",
            )
            return self._error(
                "FUSION_NO_TARGET",
                "target cleared; select a new target for the new revision",
                revision_task.task_id,
                correlation_id=correlation_id,
            )
        self.confirmation_manager.cancel(task_id)
        self._confirmed_write_tasks.pop(task_id, None)
        if task.current_state == self._task_state("EXECUTING"):
            self.task_manager.cancel_task(task_id, "user_corrected_during_execution")
            self.execution_gate.mark_completed(task_id)
        else:
            self.task_manager.correct_task(task_id)
        self._record_lifecycle(
            "task.corrected",
            task,
            correlation_id=correlation_id,
            state=task.current_state.value,
        )
        return self._error(
            "FUSION_NO_TARGET", "目标已清除，请重新选择", task_id,
            correlation_id=correlation_id,
        )

    def _undo_last(
        self, client_id: str, task_id: str, correlation_id: str = ""
    ) -> Optional[dict]:
        record = self.undo_manager.get_undo(client_id)
        if not record or (task_id and record.task_id != task_id):
            return self._error("UNDO_UNAVAILABLE", "没有可撤销的结果", task_id,
                               correlation_id=correlation_id)
        if any(item["record"].client_id == client_id for item in self._pending_undo.values()):
            return self._error("UNDO_UNAVAILABLE", "撤销等待执行端回执；不会重复执行", task_id,
                               correlation_id=correlation_id)
        provider, error = self._resolve_action_provider(record.action_name)
        if error or provider != self._undo_providers_by_task.get(record.task_id, client_id):
            return self._error("UNDO_UNAVAILABLE", "原业务执行端不可用", task_id,
                               correlation_id=correlation_id)
        response_id = self._new_request_id("undo")
        self._pending_undo[response_id] = {
            "record": record, "provider": provider, "request_id": correlation_id,
        }
        return {
            "type": "action.invoke", "requestId": response_id,
            "correlationId": correlation_id, "conversationId": record.conversation_id,
            "_targetClientId": provider,
            "payload": {
                "taskId": record.task_id, "conversationId": record.conversation_id,
                "rootTaskId": record.root_task_id, "parentTaskId": record.parent_task_id,
                "revision": record.revision, "actionName": "undo." + record.action_name,
                "arguments": {}, "undoToken": record.undo_token,
            },
        }

    def _handle_undo_result(self, msg: dict, client_id: str) -> Optional[dict]:
        correlation = str(msg.get("correlationId") or "")
        pending = self._pending_undo.get(correlation)
        if not pending or pending["provider"] != client_id:
            return None
        record = pending["record"]
        payload = msg.get("payload") or {}
        if payload.get("taskId") != record.task_id or payload.get("actionName") != "undo." + record.action_name:
            return None
        self._pending_undo.pop(correlation)
        if payload.get("success") is not True:
            response = self._error("UNDO_UNAVAILABLE", "执行端撤销失败", record.task_id,
                                   correlation_id=pending["request_id"])
        else:
            # A newer completed action must retain its own undo record.
            current = self.undo_manager.get_undo(record.client_id)
            if current and current.undo_token == record.undo_token:
                self.undo_manager.consume_undo(record.client_id)
            self.task_manager.record_undo(record.task_id)
            self._undo_providers_by_task.pop(record.task_id, None)
            response = {
                "type": "task.undo.ack", "requestId": self._new_request_id("undo.ack"),
                "correlationId": pending["request_id"], "conversationId": record.conversation_id,
                "payload": {
                    "taskId": record.task_id, "conversationId": record.conversation_id,
                    "rootTaskId": record.root_task_id, "parentTaskId": record.parent_task_id,
                    "revision": record.revision, "actionName": record.action_name,
                    "undoToken": record.undo_token,
                },
            }
            self._record_lifecycle("task.undo.ack", self.task_manager.get_task(record.task_id),
                                   request_id=response["requestId"], correlation_id=pending["request_id"],
                                   action_name=record.action_name, state="COMPLETED")
        response["_targetClientId"] = record.client_id
        return response

    def _handle_task_graph_sync(self, client_id: str, payload: dict, request_id: str) -> Optional[dict]:
        root_task_id = payload.get("rootTaskId", "")
        if not root_task_id:
            return self._error("PARAM_INVALID", "rootTaskId required", correlation_id=request_id)
        graph = self.task_manager.build_task_graph(root_task_id)
        return {
            "type": "task.graph",
            "requestId": self._new_request_id("task.graph"),
            "correlationId": request_id,
            "payload": graph,
        }

    def _current_task_response(
        self, task: Any, correlation_id: str = ""
    ) -> Optional[dict]:
        if not task:
            return None
        pending = self.confirmation_manager.get_pending(task.task_id)
        if pending:
            response_id = self._new_request_id("confirmation")
            return {
                "type": "confirmation.request",
                "requestId": response_id,
                "correlationId": correlation_id,
                "conversationId": task.conversation_id,
                "payload": {
                    "taskId": task.task_id,
                    **self._task_fields(task),
                    "actionName": pending.action_name,
                    "humanReadableSummary": pending.human_readable_summary,
                    "arguments": pending.arguments,
                    "riskLevel": pending.risk_level.value,
                    "expiresAt": int(pending.expires_at * 1000),
                },
            }
        return self._task_status(
            task, task.current_state.value, correlation_id=correlation_id
        )

    def request_action_invoke(
        self,
        task_id: str,
        request_id: str,
        action_name: str,
        arguments: dict,
        client_id: str = "default",
        idempotency_key: str = "",
    ) -> dict:
        if not self.enabled:
            return {"allowed": False, "reason": "runtime_disabled"}
        if self.execution_gate.was_invoked(task_id, action_name):
            return {"allowed": False, "reason": "duplicate_invoke"}
        if not self.action_catalog.is_action_registered(client_id, action_name):
            return {"allowed": False, "reason": "ACTION_NOT_FOUND", "error_code": "ACTION_NOT_FOUND"}
        valid, errors = self.action_catalog.validate_arguments(client_id, action_name, arguments)
        if not valid:
            return {
                "allowed": False, "reason": "SCHEMA_INVALID", "errors": errors,
                "error_code": "SCHEMA_INVALID",
            }
        allowed, reason = self.action_catalog.check_risk_policy(client_id, action_name)
        if not allowed:
            return {"allowed": False, "reason": reason, "error_code": "ACTION_FORBIDDEN"}
        descriptor = self.action_catalog.get_action(client_id, action_name)
        if descriptor and descriptor.riskLevel.value == "write":
            argument_fingerprint = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
            confirmation_grant = self._confirmed_write_tasks.get(task_id)
            if confirmation_grant != (action_name, argument_fingerprint):
                # Direct callers cannot bypass confirmation. Duplicate calls
                # remain idempotent after the one-time grant is consumed.
                if self.execution_gate.was_invoked(task_id, action_name):
                    return {"allowed": False, "reason": "duplicate_invoke"}
                return {
                    "allowed": False,
                    "reason": "CONFIRMATION_REQUIRED",
                    "error_code": "CONFIRMATION_REQUIRED",
                }
        effective_idempotency_key = idempotency_key or f"{task_id}:{action_name}"
        if not self.execution_gate.allow_invoke(
            request_id, task_id, action_name, effective_idempotency_key
        ):
            return {"allowed": False, "reason": "duplicate_invoke"}
        if descriptor and descriptor.riskLevel.value == "write":
            self._confirmed_write_tasks.pop(task_id, None)
        return {"allowed": True}

    def _resolve_action_provider(self, action_name: str) -> Tuple[str, str]:
        providers = self.action_catalog.find_action_providers(action_name)
        if not providers:
            return "", "ACTION_NOT_FOUND"
        if len(providers) > 1:
            logger.error(
                "Ambiguous action provider action_name=%s provider_client_ids=%s",
                action_name,
                providers,
            )
            return "", "ACTION_PROVIDER_AMBIGUOUS"
        return providers[0], ""

    def _provider_error_message(self, action_name: str, code: str) -> str:
        if code == "ACTION_PROVIDER_AMBIGUOUS":
            providers = self.action_catalog.find_action_providers(action_name)
            return (
                f"Action '{action_name}' has multiple providers: "
                + ", ".join(providers)
            )
        return f"Action '{action_name}' not registered"

    @staticmethod
    def _confirmation_summary(task: Any, ambiguous: bool) -> str:
        target = (task.resolved_target or {}).get("displayName", "所选区域")
        prefix = "检测到多个候选，当前目标为" if ambiguous else "已绑定目标"
        return f"{prefix}{target}，确认分析未来6小时淹没风险吗？"

    @staticmethod
    def _task_state(name: str):
        from .protocol import TaskState
        return TaskState(name)

    @staticmethod
    def _error_code(name: str):
        from .protocol import ErrorCode
        try:
            return ErrorCode(name)
        except ValueError:
            return ErrorCode.ACTION_FAILED

    def _task_status(
        self,
        task: Any,
        state: str,
        correlation_id: str = "",
        result_payload: Optional[dict] = None,
    ) -> dict:
        request_id = self._new_request_id("status")
        self._record_lifecycle(
            "task.status",
            task,
            request_id=request_id,
            correlation_id=correlation_id,
            action_name=getattr(task, "selected_action", ""),
            state=state,
        )
        payload = {
            "taskId": task.task_id,
            **self._task_fields(task),
            "state": state,
            "previousState": None,
            "updatedAt": int(time.time() * 1000),
        }
        if result_payload is not None:
            payload.update({
                "actionName": str(
                    result_payload.get("actionName") or task.selected_action
                ),
                "summary": str(result_payload.get("summary") or ""),
                "output": result_payload.get("output"),
            })
        return {
            "type": "task.status",
            "requestId": request_id,
            "correlationId": correlation_id,
            "conversationId": task.conversation_id,
            "payload": payload,
        }

    def _error(
        self,
        code: str,
        message: str,
        task_id: str = "",
        *,
        correlation_id: str = "",
    ) -> dict:
        task = self.task_manager.get_task(task_id) if task_id else None
        request_id = self._new_request_id("error")
        self._record_lifecycle(
            "task.error",
            task,
            request_id=request_id,
            correlation_id=correlation_id,
            action_name=getattr(task, "selected_action", ""),
            state=getattr(getattr(task, "current_state", None), "value", ""),
        )
        return {
            "type": "task.error",
            "requestId": request_id,
            "correlationId": correlation_id,
            "conversationId": getattr(task, "conversation_id", ""),
            "payload": {
                "taskId": task_id,
                **self._task_fields(task),
                "errorCode": code,
                "errorMessage": message,
                "recoverable": True,
            },
        }

    def _chat_reply_response(
        self, text: str, conversation_id: str, *, correlation_id: str = "",
        speech: str = "", thought: str = "",
    ) -> dict:
        """No registered action matched; the LLM answered as free-form chat
        instead. Shaped like a completed task.status so the existing
        frontend "COMPLETED -> toast + speak" handler renders it without
        any client changes, but no real Task/TaskManager entry is created."""
        request_id = self._new_request_id("chat")
        task_id = self._new_request_id("chat-task")
        self._record_lifecycle(
            "task.status",
            request_id=request_id,
            correlation_id=correlation_id,
            conversation_id=conversation_id,
            state="COMPLETED",
        )
        return {
            "type": "task.status",
            "requestId": request_id,
            "correlationId": correlation_id,
            "conversationId": conversation_id,
            "payload": {
                "taskId": task_id,
                **self._task_fields(None),
                "state": "COMPLETED",
                "previousState": None,
                "updatedAt": int(time.time() * 1000),
                "actionName": "",
                "summary": text,
                "output": {"speech": speech, "thought": thought},
            },
        }

    def get_status(self) -> dict:
        return {
            "enabled": self.enabled,
            "started": self._started,
            "fusionWindowMs": self.fusion_window_ms,
            "modules": {
                "session_manager": self.session_manager is not None,
                "client_registry": self.client_registry is not None,
                "action_catalog": self.action_catalog is not None,
                "context_store": self.context_store is not None,
                "fusion_engine": self.fusion_engine is not None,
                "intent_resolver": self.intent_resolver is not None,
                "task_manager": self.task_manager is not None,
                "confirmation_manager": self.confirmation_manager is not None,
                "undo_manager": self.undo_manager is not None,
                "security_manager": self.security_manager is not None,
                "metrics_collector": self.metrics_collector is not None,
                "execution_gate": self.execution_gate is not None,
            },
        }


__all__ = ["COMPETITION_RUNTIME_ENABLED", "ExecutionGate", "RuntimeContainer"]
