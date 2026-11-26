"""
LegacyProtocolAdapter - 新旧协议适配层

将旧协议消息（device/rock5a/gesture, system/state, ping等）
转换成内部统一事件，同时支持新 Web SDK 协议。

旧客户端继续可用，新 SDK 连接 8770。
所有业务事件最终只进入一次 TaskManager。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# 旧协议消息类型
LEGACY_TOPICS = {
    "device/rock5a/gesture",
    "device/rock5a/status",
    "device/esp32s3/imu",
    "device/esp32c3/mode_switch",
    "system/state",
}

# 新协议消息类型前缀
NEW_PROTOCOL_TYPES = {
    "client.hello", "client.auth", "client.ready", "heartbeat",
    "action.catalog", "action.catalog.ack",
    "context.update", "pointer.update",
    "speech.transcript", "intent.resolved",
    "confirmation.request", "confirmation.response",
    "action.invoke", "action.result",
    "task.status", "task.cancel", "task.correct", "task.undo", "task.error",
}


class LegacyProtocolAdapter:
    """
    协议适配层

    判断消息属于旧协议还是新协议，转换成统一内部事件。
    确保不造成重复执行。
    """

    def __init__(self):
        self._seen_request_ids: set[str] = set()

    def detect_protocol(self, raw_msg: dict) -> str:
        """
        检测消息属于哪个协议。

        Returns:
            "legacy" | "new" | "unknown"
        """
        msg_type = raw_msg.get("type", "")

        # 新协议特征：有 version + requestId + sessionId + seq
        if (raw_msg.get("version") and
                raw_msg.get("requestId") and
                msg_type in NEW_PROTOCOL_TYPES):
            return "new"

        # 旧协议特征：type="data" + topic=...，或 type="ping"/"cmd"/"connected"
        if msg_type in ("data", "ping", "cmd", "connected", "pong"):
            return "legacy"

        topic = raw_msg.get("topic", "")
        if topic in LEGACY_TOPICS:
            return "legacy"

        return "unknown"

    def adapt(self, raw_msg: dict) -> Dict[str, Any]:
        """
        将原始消息转换为统一内部事件。

        Returns:
            {
                "protocol": "legacy" | "new" | "unknown",
                "event_type": "gesture" | "state" | "speech" | "pointer" | ...,
                "topic": str (legacy topic or new type),
                "payload": dict,
                "is_replay": bool (重复消息检测),
            }
        """
        protocol = self.detect_protocol(raw_msg)

        if protocol == "legacy":
            return self._adapt_legacy(raw_msg)
        elif protocol == "new":
            return self._adapt_new(raw_msg)
        else:
            return {
                "protocol": "unknown",
                "event_type": "unknown",
                "topic": raw_msg.get("type", ""),
                "payload": raw_msg,
                "is_replay": False,
            }

    def _adapt_legacy(self, msg: dict) -> Dict[str, Any]:
        """适配旧协议消息"""
        msg_type = msg.get("type", "")
        topic = msg.get("topic", "")
        payload = msg.get("payload", {})

        # 手势数据
        if topic == "device/rock5a/gesture" or (msg_type == "data" and topic == "device/rock5a/gesture"):
            return {
                "protocol": "legacy",
                "event_type": "gesture",
                "topic": topic,
                "payload": payload,
                "is_replay": False,
            }

        # 系统状态
        if topic == "system/state" or (msg_type == "data" and topic == "system/state"):
            return {
                "protocol": "legacy",
                "event_type": "state",
                "topic": topic,
                "payload": payload,
                "is_replay": False,
            }

        # IMU
        if topic == "device/esp32s3/imu":
            return {
                "protocol": "legacy",
                "event_type": "imu",
                "topic": topic,
                "payload": payload,
                "is_replay": False,
            }

        # 模式切换
        if topic == "device/esp32c3/mode_switch":
            return {
                "protocol": "legacy",
                "event_type": "mode_switch",
                "topic": topic,
                "payload": payload,
                "is_replay": False,
            }

        # ping
        if msg_type == "ping" or (msg_type == "cmd" and msg.get("action") == "ping"):
            return {
                "protocol": "legacy",
                "event_type": "ping",
                "topic": "ping",
                "payload": {"id": msg.get("id")},
                "is_replay": False,
            }

        # connected (欢迎消息)
        if msg_type == "connected":
            return {
                "protocol": "legacy",
                "event_type": "connected",
                "topic": "connected",
                "payload": payload,
                "is_replay": False,
            }

        return {
            "protocol": "legacy",
            "event_type": "other",
            "topic": topic or msg_type,
            "payload": payload,
            "is_replay": False,
        }

    def _adapt_new(self, msg: dict) -> Dict[str, Any]:
        """适配新协议消息"""
        msg_type = msg.get("type", "")
        request_id = msg.get("requestId", "")
        payload = msg.get("payload", {})

        # 防重放
        is_replay = False
        if request_id:
            if request_id in self._seen_request_ids:
                is_replay = True
            else:
                self._seen_request_ids.add(request_id)
                # 限制内存
                if len(self._seen_request_ids) > 1000:
                    self._seen_request_ids = set(list(self._seen_request_ids)[-500:])

        # 映射新类型到事件类型
        event_type_map = {
            "pointer.update": "pointer",
            "speech.transcript": "speech",
            "context.update": "context",
            "action.catalog": "action_catalog",
            "action.result": "action_result",
            "confirmation.response": "confirmation",
            "task.cancel": "task_cancel",
            "task.correct": "task_correct",
            "task.undo": "task_undo",
            "heartbeat": "heartbeat",
            "client.hello": "client_hello",
        }

        event_type = event_type_map.get(msg_type, msg_type)

        return {
            "protocol": "new",
            "event_type": event_type,
            "topic": msg_type,
            "payload": payload,
            "is_replay": is_replay,
            "request_id": request_id,
            "session_id": msg.get("sessionId", ""),
            "client_id": msg.get("clientId", ""),
            "seq": msg.get("seq", 0),
        }

    def is_replay(self, request_id: str) -> bool:
        """检查是否为重放消息"""
        return request_id in self._seen_request_ids

    def build_legacy_broadcast(self, topic: str, payload: dict,
                               device_id: str = "", seq: int = 0) -> str:
        """构建旧协议广播消息"""
        import json
        return json.dumps({
            "type": "data",
            "topic": topic,
            "payload": payload,
            "seq": seq,
            "device_id": device_id,
            "monotonic_ts": time.monotonic(),
            "timestamp": time.time(),
        }, ensure_ascii=False)

    def build_new_message(self, msg_type: str, payload: dict,
                          request_id: str = "", session_id: str = "",
                          client_id: str = "", seq: int = 0) -> str:
        """构建新协议消息"""
        import json
        return json.dumps({
            "version": "1.0.0",
            "type": msg_type,
            "requestId": request_id,
            "sessionId": session_id,
            "clientId": client_id,
            "seq": seq,
            "timestamp": int(time.time() * 1000),
            "payload": payload,
        }, ensure_ascii=False)
