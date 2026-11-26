"""
UndoManager - 撤销管理器

设计:
1. action执行前可以保存undo token
2. 执行成功后记录undo token
3. 只撤销最近一个可撤销动作
4. 不支持撤销时明确告知
5. 高风险动作不得伪装为可撤销
"""

from __future__ import annotations

import time
import logging
import secrets
from dataclasses import dataclass
from typing import Dict, Optional, Any

from .protocol import RiskLevel

logger = logging.getLogger(__name__)


@dataclass
class UndoRecord:
    """撤销记录"""
    undo_token: str
    task_id: str
    client_id: str
    conversation_id: str
    root_task_id: str
    parent_task_id: Optional[str]
    revision: int
    action_name: str
    risk_level: RiskLevel
    created_at: float
    snapshot: Optional[Dict[str, Any]] = None  # 前端状态快照


class UndoManager:
    """撤销管理器"""

    def __init__(self):
        # client_id -> UndoRecord (只保留最近一个)
        self._records: Dict[str, UndoRecord] = {}

    def generate_token(self) -> str:
        """生成undo token"""
        return f"undo-{secrets.token_hex(12)}"

    def register_undo(self, client_id: str, task_id: str,
                      action_name: str, risk_level: RiskLevel,
                      undo_token: str,
                      snapshot: Optional[Dict[str, Any]] = None,
                      *,
                      conversation_id: str = "",
                      root_task_id: str = "",
                      parent_task_id: Optional[str] = None,
                      revision: int = 1) -> bool:
        """
        注册可撤销动作。

        高风险(critical)动作不得伪装为可撤销。
        """
        if risk_level == RiskLevel.CRITICAL:
            logger.warning(
                f"Cannot register undo for critical action '{action_name}' "
                f"(task={task_id})"
            )
            return False

        record = UndoRecord(
            undo_token=undo_token,
            task_id=task_id,
            client_id=client_id,
            conversation_id=conversation_id,
            root_task_id=root_task_id or task_id,
            parent_task_id=parent_task_id,
            revision=max(1, int(revision)),
            action_name=action_name,
            risk_level=risk_level,
            created_at=time.time(),
            snapshot=snapshot,
        )
        self._records[client_id] = record  # 只保留最近一个
        logger.info(f"Undo registered for client {client_id}: {action_name} (token={undo_token})")
        return True

    def get_undo(self, client_id: str) -> Optional[UndoRecord]:
        """获取最近可撤销动作"""
        return self._records.get(client_id)

    def is_undo_available(self, client_id: str) -> bool:
        """检查是否有可撤销动作"""
        return client_id in self._records

    def consume_undo(self, client_id: str) -> Optional[UndoRecord]:
        """消费撤销（执行撤销后清除）"""
        return self._records.pop(client_id, None)

    def clear(self, client_id: str):
        """清除客户端撤销记录"""
        self._records.pop(client_id, None)
