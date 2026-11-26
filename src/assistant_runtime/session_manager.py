"""
SessionManager - 会话管理器
负责会话创建、Token生成、会话隔离和过期清理。
"""

from __future__ import annotations

import secrets
import time
import logging
from dataclasses import dataclass, field
from typing import Dict, Optional, Set

logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 3600  # 1小时


@dataclass
class Session:
    """单个会话"""
    session_id: str
    client_id: str
    token: str
    created_at: float = field(default_factory=time.time)
    last_active_at: float = field(default_factory=time.time)
    connected: bool = False

    def is_expired(self, ttl: float = SESSION_TTL_SECONDS) -> bool:
        return (time.time() - self.last_active_at) > ttl

    def touch(self):
        self.last_active_at = time.time()


class SessionManager:
    """会话管理器 - 管理所有客户端会话"""

    def __init__(self, ttl_seconds: float = SESSION_TTL_SECONDS):
        self._sessions: Dict[str, Session] = {}  # session_id -> Session
        self._token_to_session: Dict[str, str] = {}  # token -> session_id
        self._client_sessions: Dict[str, Set[str]] = {}  # client_id -> {session_id}
        self._ttl = ttl_seconds

    def create_session(self, client_id: str) -> Session:
        """为新客户端创建会话，返回含随机token的Session"""
        session_id = f"sess-{secrets.token_hex(12)}"
        token = f"st-{secrets.token_urlsafe(32)}"
        session = Session(session_id=session_id, client_id=client_id, token=token)
        self._sessions[session_id] = session
        self._token_to_session[token] = session_id
        if client_id not in self._client_sessions:
            self._client_sessions[client_id] = set()
        self._client_sessions[client_id].add(session_id)
        logger.info(f"Session created: {session_id} for client {client_id}")
        return session

    def validate_token(self, token: str) -> Optional[Session]:
        """验证token，返回对应Session或None"""
        session_id = self._token_to_session.get(token)
        if not session_id:
            return None
        session = self._sessions.get(session_id)
        if not session or session.is_expired(self._ttl):
            self.destroy_session(session_id)
            return None
        session.touch()
        return session

    def get_session(self, session_id: str) -> Optional[Session]:
        """按ID获取会话"""
        session = self._sessions.get(session_id)
        if session and session.is_expired(self._ttl):
            self.destroy_session(session_id)
            return None
        return session

    def get_client_sessions(self, client_id: str) -> Set[str]:
        """获取客户端所有会话ID"""
        return self._client_sessions.get(client_id, set()).copy()

    def destroy_session(self, session_id: str):
        """销毁会话"""
        session = self._sessions.pop(session_id, None)
        if session:
            self._token_to_session.pop(session.token, None)
            client_set = self._client_sessions.get(session.client_id)
            if client_set:
                client_set.discard(session_id)
                if not client_set:
                    self._client_sessions.pop(session.client_id, None)
            logger.info(f"Session destroyed: {session_id}")

    def cleanup_expired(self) -> int:
        """清理过期会话，返回清理数量"""
        expired = [sid for sid, s in self._sessions.items() if s.is_expired(self._ttl)]
        for sid in expired:
            self.destroy_session(sid)
        if expired:
            logger.info(f"Cleaned up {len(expired)} expired sessions")
        return len(expired)

    @property
    def active_count(self) -> int:
        return len(self._sessions)
