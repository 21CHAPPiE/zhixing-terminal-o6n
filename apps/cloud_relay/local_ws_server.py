#!/usr/bin/env python3
"""
Rock5A 本地 WebSocket 服务（PLAN-02）

功能：
- 在 Rock5A 上开启 WebSocket 服务（端口 8770）
- PC 直接连接 ws://rock5a_ip:8770 接收手势数据
- 数据格式与当前 MQTT payload 完全相同，零协议迁移成本
- 同时支持本地 MQTT 和直连 WebSocket 两种输出
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
import socket
import time
from typing import Set, Optional, Callable, Dict, Any
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

# 抑制 websockets 库的 invalid HTTP request traceback（子网扫描等裸 TCP 连接触发）
logging.getLogger("websockets").setLevel(logging.CRITICAL)

try:
    import websockets
    from websockets.server import WebSocketServerProtocol
    WEBSOCKETS_AVAILABLE = True
except ImportError:
    WEBSOCKETS_AVAILABLE = False
    WebSocketServerProtocol = Any  # type: ignore[misc,assignment]
    logger.warning("websockets 未安装，本地 WebSocket 服务不可用")


# Display-only voice state of the voice-owner terminal page, relayed to every client so the
# business dashboard's floating orb can show it. Never handed to the Runtime.
VOICE_STATE_TOPIC = "device/o6n/voice_state"
VOICE_STATES = frozenset({"idle", "listening", "thinking", "speaking", "confirming"})


class LocalWSServer:
    """
    Rock5A 本地 WebSocket 服务

    PC 可直连 ws://rock5a_ip:8770 接收手势/传感器数据，
    延迟 <10ms（局域网），无需经过云端 MQTT。

    同时嵌入 RuntimeContainer 和 LegacyProtocolAdapter，
    在同一个端口 8770 上同时支持旧协议和新 Web SDK 协议。
    """

    def __init__(self, host: str = "0.0.0.0", port: int = 8770,
                 auth_token: Optional[str] = None,
                 allowed_origins: Optional[Set[str]] = None,
                 security_strict: Optional[bool] = None,
                 runtime_container=None):
        """
        初始化 WebSocket 服务

        Args:
            host: 监听地址
            port: 监听端口
        """
        self.host = host
        self.port = port
        self._clients: Set[WebSocketServerProtocol] = set()
        self._clients_by_id: Dict[str, WebSocketServerProtocol] = {}
        self._server = None
        self._loop = None
        self._thread = None
        self._running = False
        self._ready = False
        self._seq = 0
        self._voice_state: Dict[str, Any] = {"state": "idle", "updatedAt": 0.0}
        self._voice_state_ws = None
        self._device_id = os.getenv("ROCK5A_DEVICE_ID", socket.gethostname())
        explicit_security_config = auth_token is not None or allowed_origins is not None
        self._auth_token = (
            os.getenv("ROCK5A_WS_TOKEN", "") if auth_token is None else auth_token
        ).strip()
        if allowed_origins is None:
            raw_origins = os.getenv("ROCK5A_ALLOWED_ORIGINS", "").strip()
            self._allowed_origins = {
                origin.strip() for origin in raw_origins.split(",") if origin.strip()
            }
        else:
            self._allowed_origins = set(allowed_origins)
        if security_strict is None:
            configured_strict = os.getenv("COMPETITION_SECURITY_STRICT")
            self._security_strict = (
                configured_strict.strip().lower() in ("true", "1", "yes", "on")
                if configured_strict is not None
                else (
                    os.getenv("SYSTEM_ENV", "").strip().lower() == "production"
                    and not explicit_security_config
                )
            )
        else:
            self._security_strict = bool(security_strict)

        # 统计
        self.stats = {
            "connections_total": 0,
            "messages_sent": 0,
            "bytes_sent": 0,
            "connections_rejected": 0,
        }

        # RuntimeContainer 和协议适配层
        self._runtime = runtime_container
        self._protocol_adapter = None
        if self._runtime is not None:
            try:
                from src.assistant_runtime.legacy_protocol_adapter import LegacyProtocolAdapter
                self._protocol_adapter = LegacyProtocolAdapter()
            except ImportError:
                pass
        # 如果未传入 runtime_container，尝试自动创建
        if self._runtime is None:
            try:
                from src.assistant_runtime.runtime_container import RuntimeContainer
                self._runtime = RuntimeContainer()
                from src.assistant_runtime.legacy_protocol_adapter import LegacyProtocolAdapter
                self._protocol_adapter = LegacyProtocolAdapter()
            except ImportError:
                self._runtime = None
                self._protocol_adapter = None

    def _runtime_status(self) -> dict:
        """Readiness evidence, not an assertion that hardware/actions succeeded."""
        if self._runtime is None:
            return {"enabled": False, "started": False, "protocol_adapter": False}
        status = dict(self._runtime.get_status())
        status["undo_result_ack"] = True
        status["protocol_adapter"] = self._protocol_adapter is not None
        status["mock"] = os.getenv("ROCK5A_USE_MOCK", "").lower() in ("1", "true", "yes", "on")
        return status

    @property
    def runtime_ready(self) -> bool:
        status = self._runtime_status()
        modules = status.get("modules") or {}
        return bool(
            status.get("enabled") is True and status.get("started") is True
            and status.get("protocol_adapter") is True and status.get("mock") is not True
            and modules and all(value is True for value in modules.values())
        )

    def start(self):
        """在后台线程中启动 WebSocket 服务"""
        if not WEBSOCKETS_AVAILABLE:
            logger.error("websockets 未安装，无法启动 WebSocket 服务")
            return False

        if self._running:
            logger.warning("WebSocket 服务已在运行")
            return True

        import threading
        self._startup_event = threading.Event()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._running = True
        self._thread.start()
        if not self._startup_event.wait(timeout=3.0):
            logger.error("WebSocket 服务启动超时: %s:%s", self.host, self.port)
            return False
        return self.is_running

    def _run_loop(self):
        """在新线程中运行事件循环"""
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except RuntimeError:
            # Event loop stopped before Future completed — normal shutdown
            pass
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            self._loop.close()

    async def _serve(self):
        """启动 WebSocket 服务器"""
        try:
            self._server = await websockets.serve(
                self._handler,
                self.host,
                self.port,
                max_size=1024 * 1024,  # 1MB
                ping_interval=20,
                ping_timeout=10,
            )
            self._ready = True
            self._startup_event.set()
            self._sweeper_task = asyncio.ensure_future(self._confirmation_sweeper())
            logger.info(f"✅ 本地 WebSocket 服务已启动: ws://{self.host}:{self.port}")
            await self._server.wait_closed()
        except Exception as e:
            logger.error(f"❌ WebSocket 服务启动失败: {e}")
            self._running = False
            self._ready = False
            if hasattr(self, "_startup_event"):
                self._startup_event.set()

    @staticmethod
    def _request_path(ws: WebSocketServerProtocol) -> str:
        path = getattr(ws, "path", None)
        if path:
            return str(path)
        request = getattr(ws, "request", None)
        return str(getattr(request, "path", "") or "")

    @staticmethod
    def _request_origin(ws: WebSocketServerProtocol) -> str:
        headers = getattr(ws, "request_headers", None)
        if headers is None:
            request = getattr(ws, "request", None)
            headers = getattr(request, "headers", None)
        if headers is None:
            return ""
        try:
            return str(headers.get("Origin", "") or "")
        except Exception:
            return ""

    @staticmethod
    def _is_loopback_peer(ws: WebSocketServerProtocol) -> bool:
        remote = getattr(ws, "remote_address", None)
        return bool(remote) and remote[0] in ("127.0.0.1", "::1")

    def _authorize(self, ws: WebSocketServerProtocol):
        if self._security_strict and (not self._auth_token or not self._allowed_origins):
            return False, "security_not_configured"
        origin = self._request_origin(ws)
        # web_manager/server.py's /ws/control and /ws/audio proxies (used by Rock5A's own
        # terminal page) connect via plain websockets.connect() with no `origin=` set, so they
        # never send an Origin header — only real browsers do. A same-machine (loopback) peer
        # with no Origin can only be a local process on this device, not a foreign browser, so
        # it is exempt from the allowlist; the token check below still applies to it unchanged.
        if self._allowed_origins and origin not in self._allowed_origins:
            if not (origin == "" and self._is_loopback_peer(ws)):
                return False, "origin_not_allowed"

        if self._auth_token:
            query = parse_qs(urlparse(self._request_path(ws)).query)
            supplied = str((query.get("token") or [""])[0])
            if not hmac.compare_digest(supplied, self._auth_token):
                return False, "invalid_token"

        return True, ""

    def _validate_new_message(
        self, msg: dict, client_id: str, last_seq: int
    ) -> tuple[bool, str, int]:
        """Validate authoritative client binding and anti-replay metadata."""
        if str(msg.get("clientId") or "") != client_id:
            return False, "AUTH_FAILED", last_seq
        try:
            timestamp_ms = int(msg.get("timestamp"))
            incoming_seq = int(msg.get("seq"))
        except (TypeError, ValueError):
            return False, "SCHEMA_INVALID", last_seq
        security = getattr(self._runtime, "security_manager", None)
        if security and not security.check_timestamp(timestamp_ms):
            return False, "TIMESTAMP_EXPIRED", last_seq
        if security:
            valid_seq, reason = security.check_seq(last_seq, incoming_seq)
            if not valid_seq:
                return False, reason, last_seq
        elif incoming_seq <= last_seq:
            return False, "SEQ_DUPLICATE", last_seq
        if not str(msg.get("requestId") or ""):
            return False, "SCHEMA_INVALID", last_seq
        return True, "", incoming_seq

    @staticmethod
    def _security_error(reason: str, request_id: str = "") -> dict:
        return {
            "version": "1.0.0",
            "type": "task.error",
            "requestId": f"error-{secrets.token_hex(12)}",
            "correlationId": request_id,
            "timestamp": int(time.time() * 1000),
            "payload": {
                "taskId": "",
                "conversationId": "",
                "rootTaskId": "",
                "parentTaskId": None,
                "revision": 0,
                "errorCode": reason,
                "errorMessage": "message rejected by security policy",
                "recoverable": False,
            },
        }

    async def _handler(self, ws: WebSocketServerProtocol):
        """处理单个 WebSocket 连接"""
        authorized, reason = self._authorize(ws)
        if not authorized:
            self.stats["connections_rejected"] += 1
            logger.warning("拒绝 WebSocket 客户端: %s", reason)
            await ws.close(code=1008, reason=reason)
            return

        self._clients.add(ws)
        self.stats["connections_total"] += 1
        query = parse_qs(urlparse(self._request_path(ws)).query)
        remote_id = f"{ws.remote_address[0]}:{ws.remote_address[1]}" if ws.remote_address else "unknown"
        client_id = str((query.get("clientId") or [remote_id])[0] or remote_id)
        session_id = f"local-{secrets.token_hex(8)}"
        last_seq = -1
        # Runtime messages of one connection run in order, but off the read loop, so a slow
        # LLM call never holds back this connection's heartbeat replies.
        runtime_lock = asyncio.Lock()
        runtime_tasks: Set[asyncio.Task] = set()
        self._clients_by_id[client_id] = ws
        if self._runtime and self._runtime.enabled:
            self._runtime.client_registry.register(
                client_id, session_id, self._request_origin(ws),
                str((query.get("clientRole") or [""])[0] or ""),  # role: 同一终端的页面共享语音上下文
            )
        logger.info(
            f"🔗 WebSocket 客户端已连接: {client_id} "
            f"(session={session_id}, 当前 {len(self._clients)} 个)"
        )

        try:
            # 发送欢迎消息
            await ws.send(json.dumps({
                "type": "connected",
                "server": "rock5a",
                "protocol_version": "2.0",
                "sessionId": session_id,
                "device_id": self._device_id,
                "model": "Rock5A",
                "runtime": self._runtime_status(),
                "capabilities": {
                    "gesture": True,
                    "terminal_status": True,
                    "audio_ws_port": 8771,
                    "pairing_required": bool(self._auth_token),
                },
                "timestamp": time.time(),
            }))
            if self._voice_state["state"] != "idle":
                await ws.send(self._data_frame(VOICE_STATE_TOPIC, dict(self._voice_state)))

            # 保持连接，等待客户端消息（心跳/控制指令）
            async for raw_msg in ws:
                try:
                    msg = json.loads(raw_msg)

                    if isinstance(msg, dict) and msg.get("type") == "voice_state":
                        await self._handle_voice_state(msg, ws)
                        continue

                    # 协议适配层判断新旧协议
                    if self._protocol_adapter:
                        protocol = self._protocol_adapter.detect_protocol(msg)
                        if protocol == "new":
                            valid, security_reason, next_seq = self._validate_new_message(
                                msg, client_id, last_seq
                            )
                            if not valid:
                                logger.warning(
                                    "WebSocket protocol message rejected: %s", security_reason
                                )
                                await ws.send(json.dumps(self._security_error(
                                    security_reason, str(msg.get("requestId") or "")
                                )))
                                continue
                            last_seq = next_seq

                        adapted = self._protocol_adapter.adapt(msg)
                        protocol = adapted.get("protocol", "unknown")

                        # 防重放
                        if adapted.get("is_replay", False):
                            logger.warning(f"Replay message blocked: {msg.get('requestId', '')}")
                            continue

                        if protocol == "new":
                            # 新协议消息交给 RuntimeContainer 处理
                            if self._runtime and self._runtime.enabled:
                                routed = {**msg, "sessionId": msg.get("sessionId") or session_id}
                                if msg.get("type") == "heartbeat":
                                    # Stateless liveness ack: answer immediately.
                                    response = self._runtime.handle_new_protocol_message(
                                        routed, client_id=client_id
                                    )
                                    if response:
                                        await self._send_runtime_response(
                                            response, ws, client_id
                                        )
                                else:
                                    task = asyncio.ensure_future(self._dispatch_runtime(
                                        runtime_lock, routed, ws, client_id
                                    ))
                                    runtime_tasks.add(task)
                                    task.add_done_callback(runtime_tasks.discard)
                            continue

                        # 旧协议继续正常处理

                    # 处理客户端发来的控制指令
                    is_ping = (
                        msg.get("type") == "ping"
                        or (msg.get("type") == "cmd" and msg.get("action") == "ping")
                    )
                    if is_ping:
                        await ws.send(json.dumps({
                            "type": "pong",
                            "id": msg.get("id"),
                            "device_id": self._device_id,
                            "timestamp": time.time(),
                        }))
                except json.JSONDecodeError:
                    pass

        except websockets.exceptions.ConnectionClosed:
            pass
        except Exception as e:
            logger.warning(f"WebSocket 处理异常: {e}")
        finally:
            if runtime_tasks:
                await asyncio.gather(*list(runtime_tasks), return_exceptions=True)
            self._clients.discard(ws)
            if self._voice_state_ws is ws:
                self._voice_state_ws = None
                await self._set_voice_state("idle")
            if self._clients_by_id.get(client_id) is ws:
                self._clients_by_id.pop(client_id, None)
                if self._runtime and self._runtime.enabled:
                    self._runtime.on_client_disconnect(client_id, session_id)
            logger.info(f"🔌 WebSocket 客户端已断开: {client_id} (剩余 {len(self._clients)} 个)")

    @property
    def voice_state(self) -> Dict[str, Any]:
        return dict(self._voice_state)

    def _data_frame(self, topic: str, payload: Dict[str, Any]) -> str:
        self._seq += 1
        return json.dumps({
            "type": "data", "topic": topic, "payload": payload, "seq": self._seq,
            "device_id": self._device_id, "monotonic_ts": time.monotonic(),
            "timestamp": time.time(),
        }, ensure_ascii=False)

    async def _handle_voice_state(self, msg: dict, ws: WebSocketServerProtocol) -> None:
        state = msg.get("state")
        if not isinstance(state, str) or state not in VOICE_STATES:
            return
        self._voice_state_ws = ws
        await self._set_voice_state(state)

    async def _set_voice_state(self, state: str) -> None:
        self._voice_state = {"state": state, "updatedAt": time.time()}
        await self._broadcast_raw(self._data_frame(VOICE_STATE_TOPIC, dict(self._voice_state)))

    async def _dispatch_runtime(
        self,
        lock: asyncio.Lock,
        msg: dict,
        ws: WebSocketServerProtocol,
        client_id: str,
    ) -> None:
        async with lock:
            try:
                response = await self._runtime.handle_new_protocol_message_async(
                    msg, client_id=client_id
                )
                if response:
                    await self._send_runtime_response(response, ws, client_id)
            except websockets.exceptions.ConnectionClosed:
                pass
            except Exception as e:
                logger.warning(f"Runtime 消息处理异常 type={msg.get('type', '')}: {e}")

    async def _deliver_expired_confirmations(self) -> None:
        """Tell each client that its pending confirmation timed out (it never executes)."""
        if not (self._runtime and self._runtime.enabled):
            return
        for response in self._runtime.expire_confirmations():
            target = str(response.get("_targetClientId") or "")
            try:
                await self._send_runtime_response(response, None, target)
            except Exception as e:
                logger.warning(f"确认超时通知发送失败 client={target}: {e}")

    async def _confirmation_sweeper(self, interval_s: float = 1.0) -> None:
        while self._running:
            await asyncio.sleep(interval_s)
            try:
                await self._deliver_expired_confirmations()
            except Exception as e:
                logger.warning(f"确认超时清扫异常: {e}")

    async def _send_runtime_response(
        self,
        response: dict,
        source_ws: WebSocketServerProtocol,
        source_client_id: str,
    ) -> None:
        """Deliver a Runtime response to its explicit client route."""
        outbound = dict(response)
        follow_ups = outbound.pop("_followUps", None) or []
        if follow_ups:
            # A multi-step plan: one provider result also starts the next step and updates the
            # requesting terminal.  Each message keeps its own route; one failed send does not
            # swallow the others.
            for item in [outbound, *follow_ups]:
                try:
                    await self._send_runtime_response(item, source_ws, source_client_id)
                except Exception as e:
                    logger.warning(f"Runtime 后续消息发送失败 type={item.get('type', '')}: {e}")
            return
        target_client_id = str(
            outbound.pop("_targetClientId", "") or source_client_id
        )
        target_ws = self._clients_by_id.get(target_client_id)
        if target_ws is None and target_client_id == source_client_id:
            target_ws = source_ws
        if target_ws is None:
            logger.error(
                "Runtime response delivery failed type=%s source_client=%s target_client=%s",
                outbound.get("type", ""),
                source_client_id,
                target_client_id,
            )
            return
        encoded = json.dumps(outbound, ensure_ascii=False)
        await target_ws.send(encoded)
        self.stats["messages_sent"] += 1
        self.stats["bytes_sent"] += len(encoded)
        logger.info(
            "Runtime response delivered type=%s source_client=%s target_client=%s",
            outbound.get("type", ""),
            source_client_id,
            target_client_id,
        )

    def broadcast(self, topic: str, payload: Dict[str, Any]):
        """
        向所有连接的客户端广播消息

        Args:
            topic: 消息主题（与 MQTT topic 保持一致）
            payload: 消息内容
        """
        # 手势数据同时进入 RuntimeContainer（不创建第二个TaskManager）
        if topic == "device/rock5a/gesture" and self._runtime and self._runtime.enabled:
            try:
                self._runtime.on_gesture_data(payload)
            except Exception as e:
                logger.warning(f"RuntimeContainer on_gesture_data error: {e}")

        if not self._clients or not self._running:
            return

        self._seq += 1
        message = json.dumps({
            "type": "data",
            "topic": topic,
            "payload": payload,
            "seq": self._seq,
            "device_id": self._device_id,
            "monotonic_ts": time.monotonic(),
            "timestamp": time.time(),
        }, ensure_ascii=False)

        # 异步广播
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(
                self._broadcast_raw(message),
                self._loop
            )

    async def _broadcast_raw(self, message: str):
        """向所有客户端发送原始消息"""
        if not self._clients:
            return

        closed = set()
        for ws in self._clients.copy():
            try:
                await ws.send(message)
                self.stats["messages_sent"] += 1
                self.stats["bytes_sent"] += len(message)
            except websockets.exceptions.ConnectionClosed:
                closed.add(ws)
            except Exception:
                closed.add(ws)

        # 清理已断开的连接
        self._clients -= closed

    def publish_gesture(self, gesture: str, x: float, y: float):
        """
        发布手势数据（与 MQTT payload 格式一致）

        Args:
            gesture: 手势类型
            x: x 坐标 (0-1)
            y: y 坐标 (0-1)
        """
        self.broadcast("device/rock5a/gesture", {
            "gesture": gesture,
            "x": x,
            "y": y,
        })

    def publish_imu(self, pitch: float, roll: float, yaw: float):
        """发布 IMU 数据"""
        self.broadcast("device/esp32s3/imu", {
            "pitch": pitch,
            "roll": roll,
            "yaw": yaw,
        })

    def publish_mode_switch(self, mode: str):
        """发布模式切换"""
        self.broadcast("device/esp32c3/mode_switch", {
            "mode": mode,
        })

    def publish_system_state(self, state: Dict[str, Any]):
        """发布系统状态"""
        self.broadcast("system/state", state)

    def get_client_count(self) -> int:
        """获取当前连接的客户端数量"""
        return len(self._clients)

    @property
    def client_count(self) -> int:
        """Property alias used by the terminal GUI/status collectors."""
        return len(self._clients)

    @property
    def is_running(self) -> bool:
        """是否处于"运行中"状态 (供外部决定是否对外广播发现服务)"""
        return bool(self._running and self._ready and self._server is not None)

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息"""
        return {
            **self.stats,
            "current_clients": len(self._clients),
            "running": self.is_running,
        }

    def stop(self):
        """停止 WebSocket 服务"""
        self._running = False
        self._ready = False
        if self._loop and self._loop.is_running():
            async def shutdown():
                clients = list(self._clients)
                for client in clients:
                    try:
                        await client.close(code=1001, reason="server_shutdown")
                    except Exception:
                        pass
                self._clients.clear()
                if self._server:
                    self._server.close()
                    await self._server.wait_closed()

            try:
                future = asyncio.run_coroutine_threadsafe(shutdown(), self._loop)
                future.result(timeout=3)
            except Exception:
                self._loop.call_soon_threadsafe(self._loop.stop)
        elif self._server:
            self._server.close()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        logger.info("WebSocket 服务已停止")


# 全局单例
_ws_server: Optional[LocalWSServer] = None


def get_ws_server(host: str = "0.0.0.0", port: int = 8770) -> LocalWSServer:
    """获取全局 WebSocket 服务单例"""
    global _ws_server
    if _ws_server is None:
        _ws_server = LocalWSServer(host=host, port=port)
    return _ws_server


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    server = LocalWSServer(port=8770)
    server.start()

    print("本地 WebSocket 服务运行中 (ws://0.0.0.0:8770)")
    print("按 Ctrl+C 停止")

    try:
        import time as t
        while True:
            t.sleep(1)
            # 测试广播
            server.publish_gesture("open_palm", 0.5, 0.5)
    except KeyboardInterrupt:
        server.stop()
