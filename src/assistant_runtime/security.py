"""
SecurityManager - 安全管理器

比赛MVP级最小安全闭环:
1. 启动时生成随机session token
2. 浏览器连接时验证token
3. Origin白名单
4. 客户端ID
5. 消息Schema校验
6. seq去重
7. timestamp过期检查
8. requestId防重放
9. 动作白名单
10. 参数Schema校验
11. 禁止执行任意JavaScript字符串
12. API Key不得发送到浏览器
13. 日志脱敏
14. 连接失败和认证失败日志
15. 断线后不自动继续待确认的write动作
16. WebSocket监听地址默认只允许localhost
17. 局域网模式需要明确警告
"""

from __future__ import annotations

import os
import time
import secrets
import logging
import hmac
from typing import Set, Optional

logger = logging.getLogger(__name__)

# 消息过期阈值
MESSAGE_MAX_AGE_S = 30  # 30秒


class SecurityManager:
    """安全管理器"""

    def __init__(
        self,
        allowed_origins: Optional[Set[str]] = None,
        allow_lan: bool = False,
        message_max_age_s: float = MESSAGE_MAX_AGE_S,
    ):
        """
        Args:
            allowed_origins: 允许的Origin白名单
            allow_lan: 是否允许局域网访问（False=仅localhost）
            message_max_age_s: 消息过期阈值
        """
        # 启动时生成随机session token
        self._session_token = secrets.token_urlsafe(32)
        self._allowed_origins = allowed_origins or set()
        self._allow_lan = allow_lan
        self._message_max_age_s = message_max_age_s

        if not allow_lan:
            logger.warning(
                "🔒 安全模式: WebSocket仅允许localhost连接。"
                "如需局域网访问，请显式设置 allow_lan=True。"
            )
        if allow_lan:
            logger.warning(
                "⚠️  局域网模式已启用！请确保网络环境安全。"
            )

    @property
    def session_token(self) -> str:
        """获取当前会话token"""
        return self._session_token

    def get_bind_host(self) -> str:
        """获取绑定的主机地址"""
        if self._allow_lan:
            return "0.0.0.0"
        return "localhost"

    def check_origin(self, origin: str) -> bool:
        """检查Origin白名单"""
        if not self._allowed_origins:
            return True  # 未配置白名单则允许（开发模式）
        return origin in self._allowed_origins

    def check_token(self, supplied_token: str) -> bool:
        """验证token (HMAC compare_digest 防时序攻击)"""
        if not self._session_token:
            return True  # 未设置token则允许
        return hmac.compare_digest(supplied_token, self._session_token)

    def check_timestamp(self, timestamp_ms: int) -> bool:
        """检查消息是否过期"""
        age_s = (time.time() * 1000 - timestamp_ms) / 1000
        return abs(age_s) < self._message_max_age_s

    def check_seq(self, client_last_seq: int, incoming_seq: int) -> tuple[bool, str]:
        """检查seq（去重 + 乱序）"""
        if incoming_seq <= client_last_seq:
            if incoming_seq == client_last_seq:
                return False, "SEQ_DUPLICATE"
            return False, "SEQ_OUT_OF_ORDER"
        return True, ""

    def check_request_id(self, seen_ids: Set[str], request_id: str) -> bool:
        """检查requestId防重放"""
        return request_id not in seen_ids

    def sanitize_log(self, text: str) -> str:
        """日志脱敏：隐藏token、API key等敏感信息"""
        # 脱敏 st- 开头的token
        import re
        sanitized = str(text)
        sanitized = re.sub(
            r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+",
            r"\1***",
            sanitized,
        )
        def redact_named_secret(match):
            value = match.group(3)
            prefix = next(
                (candidate for candidate in ("st-", "agw-", "sk-") if value.startswith(candidate)),
                "",
            )
            return f"{match.group(1)}{match.group(2)}{prefix}***" if prefix else f"{match.group(1)}{match.group(2)}***"

        sanitized = re.sub(
            r"(?i)(token|api[_-]?key|api[_-]?secret|secret)(\s*[=:]\s*)"
            r"([^\s&,;\"']+)",
            redact_named_secret,
            sanitized,
        )
        sanitized = re.sub(r"\b(?:st|agw|sk)-[A-Za-z0-9_-]{8,}\b", "***", sanitized)
        # 脱敏 agw- 开头的API key
        sanitized = re.sub(r'agw-[A-Za-z0-9_-]{20,}', '***', sanitized)
        # 脱敏 Bearer token
        sanitized = re.sub(r'Bearer\s+[A-Za-z0-9_-]{20,}', 'Bearer ***', sanitized)
        return sanitized

    def log_auth_failure(self, reason: str, client_info: str = ""):
        """记录认证失败日志"""
        logger.warning(f"🚫 认证失败: {reason} ({client_info})")

    def log_connection_failure(self, reason: str, client_info: str = ""):
        """记录连接失败日志"""
        logger.warning(f"🚫 连接失败: {reason} ({client_info})")
