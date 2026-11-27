"""
ClientRegistry - 客户端注册表
管理客户端连接、心跳和seq追踪。
"""

from __future__ import annotations

import time
import logging
from dataclasses import dataclass, field
from typing import Dict, Optional, Set
from collections import defaultdict

logger = logging.getLogger(__name__)

CLIENT_TIMEOUT_SECONDS = 30


@dataclass
class ClientInfo:
    """客户端信息"""
    client_id: str
    session_id: str
    connected_at: float = field(default_factory=time.time)
    last_heartbeat_at: float = field(default_factory=time.time)
    last_seq: int = 0
    seen_request_ids: Set[str] = field(default_factory=set)
    registered_actions: Set[str] = field(default_factory=set)
    origin: str = ""
    role: str = ""  # clientRole from the handshake, e.g. local_terminal / business_dashboard

    def is_alive(self, timeout: float = CLIENT_TIMEOUT_SECONDS) -> bool:
        return (time.time() - self.last_heartbeat_at) < timeout

    def check_seq(self, seq: int) -> bool:
        """检查seq是否有效（大于上一次且不重复）"""
        return seq > self.last_seq

    def update_seq(self, seq: int):
        if seq > self.last_seq:
            self.last_seq = seq

    def check_request_id(self, request_id: str) -> bool:
        """检查requestId是否未见过（防重放）"""
        return request_id not in self.seen_request_ids

    def record_request_id(self, request_id: str):
        self.seen_request_ids.add(request_id)
        # 限制内存：只保留最近500个
        if len(self.seen_request_ids) > 500:
            self.seen_request_ids = set(list(self.seen_request_ids)[-500:])


class ClientRegistry:
    """客户端注册表"""

    def __init__(self):
        self._clients: Dict[str, ClientInfo] = {}  # client_id -> ClientInfo

    def register(self, client_id: str, session_id: str, origin: str = "", role: str = "") -> ClientInfo:
        """注册新客户端连接"""
        info = ClientInfo(client_id=client_id, session_id=session_id, origin=origin,
                          role=str(role or "")[:40])
        self._clients[client_id] = info
        logger.info(f"Client registered: {client_id} (session={session_id})")
        return info

    def unregister(self, client_id: str):
        """注销客户端"""
        if self._clients.pop(client_id, None):
            logger.info(f"Client unregistered: {client_id}")

    def get(self, client_id: str) -> Optional[ClientInfo]:
        return self._clients.get(client_id)

    def heartbeat(self, client_id: str):
        """更新心跳"""
        info = self._clients.get(client_id)
        if info:
            info.last_heartbeat_at = time.time()

    def update_actions(self, client_id: str, action_names: Set[str]):
        """更新客户端已注册动作"""
        info = self._clients.get(client_id)
        if info:
            info.registered_actions = action_names

    def get_active_clients(self) -> Dict[str, ClientInfo]:
        """获取所有活跃客户端"""
        return {cid: info for cid, info in self._clients.items() if info.is_alive()}

    def cleanup_stale(self) -> int:
        """清理超时客户端"""
        stale = [cid for cid, info in self._clients.items() if not info.is_alive()]
        for cid in stale:
            self.unregister(cid)
        return len(stale)

    @property
    def count(self) -> int:
        return len(self._clients)
