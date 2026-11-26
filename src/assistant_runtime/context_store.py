"""
ContextStore - 跨模态上下文存储
保存前端上报的页面状态和手势/语音最近事件。
"""

from __future__ import annotations

import time
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class PointerTarget:
    """手势空间指向目标"""
    object_id: str = ""
    object_type: str = ""
    display_name: str = ""
    confidence: float = 0.0
    screen_x: float = 0.0
    screen_y: float = 0.0
    timestamp: float = 0.0
    candidates: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class SpeechEvent:
    """语音事件"""
    text: str = ""
    is_final: bool = True
    language: str = "zh"
    timestamp: float = 0.0


@dataclass
class ClientContext:
    """单个客户端的完整上下文"""
    # 页面状态
    page_id: str = ""
    route: str = ""
    open_panels: List[str] = field(default_factory=list)
    selected_object: Optional[Dict[str, Any]] = None
    selectable_targets: List[Dict[str, Any]] = field(default_factory=list)
    map_range: Optional[Dict[str, float]] = None
    layers: List[str] = field(default_factory=list)
    available_actions: List[str] = field(default_factory=list)
    client_role: str = ""

    # SYYC continuous construction context (bounded, no unbounded transcript).
    conversation_id: str = ""
    simulation_time: str = ""
    plan_version: str = ""
    selected_building: Optional[str] = None
    selected_floor: Optional[str] = None
    selected_component: Optional[str] = None
    selected_task: Optional[str] = None
    selected_event: Optional[str] = None
    pending_confirmation_task_id: Optional[str] = None
    recent_actions: List[str] = field(default_factory=list)
    rolling_summary: str = ""
    conversation_history: List[Dict[str, Any]] = field(default_factory=list)

    # 最近手势指向
    last_pointer: Optional[PointerTarget] = None
    last_pointer_time: float = 0.0

    # 最近语音
    last_speech: Optional[SpeechEvent] = None
    last_speech_time: float = 0.0

    # 任务状态
    current_task_id: str = ""
    control_state: str = "IDLE"

    # 元数据
    client_id: str = ""
    session_id: str = ""
    updated_at: float = field(default_factory=time.time)

    def update_page_context(self, payload: Dict[str, Any]):
        """从 context.update payload 更新页面状态"""
        self.page_id = payload.get("pageId", self.page_id)
        self.route = payload.get("route", self.route)
        self.open_panels = payload.get("openPanels", self.open_panels)
        self.selected_object = payload.get("selectedObject", self.selected_object)
        targets = payload.get("selectableTargets")
        if isinstance(targets, list):
            self.selectable_targets = [
                {"objectId": str(t.get("objectId", "")), "objectType": str(t.get("objectType", "")),
                 "displayName": str(t.get("displayName", "")),
                 "aliases": [str(a) for a in (t.get("aliases") or [])[:6]]}
                for t in targets[:60] if isinstance(t, dict) and t.get("objectId")
            ]
        self.map_range = payload.get("mapRange", self.map_range)
        self.layers = payload.get("layers", self.layers)
        self.available_actions = payload.get("availableActions", self.available_actions)
        self.client_role = payload.get("clientRole", self.client_role)
        self.conversation_id = payload.get("conversationId", self.conversation_id)
        self.simulation_time = payload.get("simulationTime", self.simulation_time)
        self.plan_version = payload.get("planVersion", self.plan_version)
        self.selected_building = payload.get("selectedBuilding", self.selected_building)
        self.selected_floor = payload.get("selectedFloor", self.selected_floor)
        self.selected_component = payload.get("selectedComponent", self.selected_component)
        self.selected_task = payload.get("selectedTask", self.selected_task)
        self.selected_event = payload.get("selectedEvent", self.selected_event)
        self.pending_confirmation_task_id = payload.get(
            "pendingConfirmationTaskId", self.pending_confirmation_task_id)
        actions = payload.get("recentActions")
        if isinstance(actions, list):
            self.recent_actions = [str(item) for item in actions[-8:]]
        self.rolling_summary = str(payload.get("rollingSummary", self.rolling_summary))[-700:]
        turns = payload.get("recentTurns")
        if isinstance(turns, list):
            self.conversation_history = [
                {"role": str(item.get("role", "")), "text": str(item.get("text", ""))}
                for item in turns[-12:] if isinstance(item, dict)
            ]
        self.updated_at = time.time()

    def update_pointer(self, payload: Dict[str, Any]):
        """从 pointer.update payload 更新指向目标"""
        self.last_pointer = PointerTarget(
            object_id=payload.get("objectId", ""),
            object_type=payload.get("objectType", ""),
            display_name=payload.get("displayName", ""),
            confidence=float(payload.get("confidence", 0.0)),
            screen_x=float(payload.get("screenX", 0.0)),
            screen_y=float(payload.get("screenY", 0.0)),
            timestamp=float(payload.get("timestamp", time.time() * 1000)),
            candidates=[
                candidate for candidate in payload.get("candidates", [])
                if isinstance(candidate, dict)
                and candidate.get("objectId")
                and candidate.get("displayName")
            ],
        )
        self.last_pointer_time = time.time()

    def clear_pointer(self):
        """Remove the resolved business target without changing page state."""
        self.last_pointer = None
        self.last_pointer_time = 0.0
        self.updated_at = time.time()

    def update_speech(self, payload: Dict[str, Any]):
        """从 speech.transcript payload 更新语音"""
        self.last_speech = SpeechEvent(
            text=payload.get("text", ""),
            is_final=payload.get("isFinal", True),
            language=payload.get("language", "zh"),
            timestamp=time.time(),
        )
        self.last_speech_time = time.time()
        if self.last_speech.is_final and self.last_speech.text:
            self.conversation_history.append({"role": "user", "text": self.last_speech.text})
            if len(self.conversation_history) > 12:
                compacted = self.conversation_history[:-12]
                fragment = "；".join(
                    f"{item.get('role', 'user')}:{item.get('text', '')}" for item in compacted)
                self.rolling_summary = (self.rolling_summary + "；" + fragment)[-700:]
                self.conversation_history = self.conversation_history[-12:]

    def to_dict(self) -> Dict[str, Any]:
        """序列化为字典"""
        return {
            "pageId": self.page_id,
            "route": self.route,
            "openPanels": self.open_panels,
            "selectedObject": self.selected_object,
            "selectableTargets": self.selectable_targets,
            "mapRange": self.map_range,
            "layers": self.layers,
            "availableActions": self.available_actions,
            "clientRole": self.client_role,
            "conversationId": self.conversation_id,
            "simulationTime": self.simulation_time,
            "planVersion": self.plan_version,
            "selectedBuilding": self.selected_building,
            "selectedFloor": self.selected_floor,
            "selectedComponent": self.selected_component,
            "selectedTask": self.selected_task,
            "selectedEvent": self.selected_event,
            "pendingConfirmationTaskId": self.pending_confirmation_task_id,
            "recentActions": self.recent_actions,
            "rollingSummary": self.rolling_summary,
            "recentTurns": self.conversation_history[-12:],
            "lastPointer": {
                "objectId": self.last_pointer.object_id,
                "displayName": self.last_pointer.display_name,
                "confidence": self.last_pointer.confidence,
            } if self.last_pointer else None,
            "lastPointerAgeMs": int((time.time() - self.last_pointer_time) * 1000) if self.last_pointer_time else None,
            "lastSpeech": {
                "text": self.last_speech.text,
                "isFinal": self.last_speech.is_final,
            } if self.last_speech else None,
            "lastSpeechAgeMs": int((time.time() - self.last_speech_time) * 1000) if self.last_speech_time else None,
            "currentTaskId": self.current_task_id,
            "controlState": self.control_state,
        }


class ContextStore:
    """跨模态上下文存储"""

    def __init__(self):
        self._contexts: Dict[str, ClientContext] = {}

    @staticmethod
    def _context_key(client_id: str, session_id: str = "") -> str:
        return f"{client_id}\x1f{session_id}" if session_id else client_id

    def get_context(self, client_id: str, session_id: str = "") -> ClientContext:
        """获取或创建客户端上下文"""
        key = self._context_key(client_id, session_id)
        if key not in self._contexts:
            self._contexts[key] = ClientContext(
                client_id=client_id, session_id=session_id
            )
        return self._contexts[key]

    def update_context(self, client_id: str, payload: Dict[str, Any], session_id: str = ""):
        """更新页面上下文"""
        ctx = self.get_context(client_id, session_id)
        ctx.update_page_context(payload)

    def update_pointer(self, client_id: str, payload: Dict[str, Any], session_id: str = ""):
        """更新手势指向"""
        ctx = self.get_context(client_id, session_id)
        ctx.update_pointer(payload)

    def update_speech(self, client_id: str, payload: Dict[str, Any], session_id: str = ""):
        """更新语音转写"""
        ctx = self.get_context(client_id, session_id)
        ctx.update_speech(payload)

    def get_pointer(self, client_id: str, session_id: str = "") -> Optional[PointerTarget]:
        """获取最近指向"""
        ctx = self._contexts.get(self._context_key(client_id, session_id))
        return ctx.last_pointer if ctx else None

    def clear_pointer(self, client_id: str, session_id: str = ""):
        """Clear a pointer inside the same client/session isolation domain."""
        ctx = self._contexts.get(self._context_key(client_id, session_id))
        if ctx:
            ctx.clear_pointer()

    def get_speech(self, client_id: str, session_id: str = "") -> Optional[SpeechEvent]:
        """获取最近语音"""
        ctx = self._contexts.get(self._context_key(client_id, session_id))
        return ctx.last_speech if ctx else None

    def remove_client(self, client_id: str, session_id: str = ""):
        """移除客户端上下文"""
        if session_id:
            self._contexts.pop(self._context_key(client_id, session_id), None)
            return
        prefix = f"{client_id}\x1f"
        for key in [key for key in self._contexts if key == client_id or key.startswith(prefix)]:
            self._contexts.pop(key, None)

    def get_snapshot(self, client_id: str, session_id: str = "") -> Dict[str, Any]:
        """获取上下文快照"""
        ctx = self._contexts.get(self._context_key(client_id, session_id))
        return ctx.to_dict() if ctx else {}
