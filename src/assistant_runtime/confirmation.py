"""
ConfirmationManager - 确认管理器

风险策略:
- read: 可直接执行（可配置需确认）
- write: 必须确认后执行
- critical: 默认禁用，启用需二次确认
"""

from __future__ import annotations

import time
import logging
import secrets
import copy
from dataclasses import dataclass
from typing import Dict, Optional

from .protocol import RiskLevel

logger = logging.getLogger(__name__)

CONFIRMATION_TIMEOUT_S = 30  # 确认超时30秒


@dataclass
class ConfirmationRecord:
    """确认记录"""
    task_id: str
    action_name: str
    human_readable_summary: str
    arguments: dict
    risk_level: RiskLevel
    expires_at: float
    accepted: Optional[bool] = None  # None=pending, True/False=resolved


class ConfirmationManager:
    """确认管理器"""

    def __init__(self, timeout_s: float = CONFIRMATION_TIMEOUT_S,
                 read_needs_confirmation: bool = False):
        self._timeout_s = timeout_s
        self._read_needs_confirmation = read_needs_confirmation
        self._pending: Dict[str, ConfirmationRecord] = {}  # task_id -> record

    def needs_confirmation(self, risk_level: RiskLevel) -> bool:
        """判断是否需要确认"""
        if risk_level == RiskLevel.READ:
            return self._read_needs_confirmation
        if risk_level == RiskLevel.WRITE:
            return True
        if risk_level == RiskLevel.CRITICAL:
            return True  # 二次确认
        return True

    def create_confirmation(self, task_id: str, action_name: str,
                            summary: str, arguments: dict,
                            risk_level: RiskLevel) -> ConfirmationRecord:
        """创建确认请求"""
        record = ConfirmationRecord(
            task_id=task_id,
            action_name=action_name,
            human_readable_summary=summary,
            arguments=copy.deepcopy(arguments),
            risk_level=risk_level,
            expires_at=time.time() + self._timeout_s,
        )
        self._pending[task_id] = record
        logger.info(f"Confirmation requested for task {task_id}: {summary}")
        return record

    def resolve_confirmation(self, task_id: str, accepted: bool) -> Optional[ConfirmationRecord]:
        """解决确认请求"""
        record = self._pending.pop(task_id, None)
        if not record:
            return None
        if time.time() > record.expires_at:
            logger.warning("Expired confirmation rejected for task %s", task_id)
            return None
        record.accepted = accepted
        logger.info(
            "Confirmation %s for task %s",
            "accepted" if accepted else "rejected",
            task_id,
        )
        return record

    def get_pending(self, task_id: str) -> Optional[ConfirmationRecord]:
        """获取待确认记录"""
        record = self._pending.get(task_id)
        if record and time.time() > record.expires_at:
            self._pending.pop(task_id, None)
            return None
        return record

    def is_expired(self, task_id: str) -> bool:
        """检查确认是否已过期"""
        record = self._pending.get(task_id)
        if not record:
            return True
        return time.time() > record.expires_at

    def cancel(self, task_id: str):
        """取消确认"""
        self._pending.pop(task_id, None)

    @property
    def timeout_s(self) -> float:
        return self._timeout_s

    def pop_expired(self) -> list:
        """取出所有已超时的确认记录（每条只返回一次），由 Runtime 负责通知客户端。"""
        now = time.time()
        # 快照后再 pop：语音请求在工作线程里也会读写 _pending。
        expired = [tid for tid, r in list(self._pending.items()) if now > r.expires_at]
        records = (self._pending.pop(tid, None) for tid in expired)
        return [record for record in records if record is not None]

    def cleanup_expired(self) -> int:
        """清理过期确认"""
        now = time.time()
        expired = [tid for tid, r in self._pending.items() if now > r.expires_at]
        for tid in expired:
            self._pending.pop(tid, None)
        return len(expired)
