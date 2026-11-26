"""
ActionCatalog - 动作白名单目录
管理前端注册的动作描述，校验动作名称和参数Schema。
Python端只保存动作元数据（name, description, inputSchema, riskLevel），
不接收和执行网页传来的任意源代码。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Set

from .protocol import ActionDescriptor, RiskLevel, validate_schema

logger = logging.getLogger(__name__)

# 动作命名空间正则: namespace.actionName
ACTION_NAME_PATTERN = re.compile(r'^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$')


class ActionCatalog:
    """动作白名单目录"""

    def __init__(self):
        # client_id -> {action_name -> ActionDescriptor}
        self._catalogs: Dict[str, Dict[str, ActionDescriptor]] = {}

    def register_actions(self, client_id: str, actions: List[ActionDescriptor]) -> Set[str]:
        """注册/更新客户端的动作目录，返回有效的动作名集合"""
        catalog = {}
        for action in actions:
            if not ACTION_NAME_PATTERN.match(action.name):
                logger.warning(f"Invalid action name format: {action.name} (expected namespace.actionName)")
                continue
            catalog[action.name] = action
        self._catalogs[client_id] = catalog
        logger.info(f"Registered {len(catalog)} actions for client {client_id}")
        return set(catalog.keys())

    def unregister_client(self, client_id: str):
        """移除客户端的所有动作"""
        self._catalogs.pop(client_id, None)

    def get_action(self, client_id: str, action_name: str) -> Optional[ActionDescriptor]:
        """获取单个动作描述"""
        catalog = self._catalogs.get(client_id, {})
        return catalog.get(action_name)

    def is_action_registered(self, client_id: str, action_name: str) -> bool:
        """检查动作是否已注册"""
        return action_name in self._catalogs.get(client_id, {})

    def get_all_actions(self, client_id: str) -> List[ActionDescriptor]:
        """获取客户端所有已注册动作"""
        return list(self._catalogs.get(client_id, {}).values())

    def get_action_names(self, client_id: str) -> Set[str]:
        """获取客户端所有已注册动作名"""
        return set(self._catalogs.get(client_id, {}).keys())

    def get_global_actions(self) -> List[Dict[str, Any]]:
        """获取所有客户端动作及其 owner，保留 provider 归属信息。"""
        actions: List[Dict[str, Any]] = []
        for client_id in sorted(self._catalogs):
            for action_name in sorted(self._catalogs[client_id]):
                actions.append({
                    "action_name": action_name,
                    "provider_client_id": client_id,
                    "metadata": self._catalogs[client_id][action_name],
                })
        return actions

    def get_global_action_names(self) -> Set[str]:
        """获取当前所有 provider 上报的动作名。"""
        return {
            action_name
            for catalog in self._catalogs.values()
            for action_name in catalog
        }

    def find_action_providers(self, action_name: str) -> List[str]:
        """按确定顺序返回动作的所有 provider，供冲突检测使用。"""
        return sorted(
            client_id
            for client_id, catalog in self._catalogs.items()
            if action_name in catalog
        )

    def find_action_provider(self, action_name: str) -> Optional[str]:
        """仅在动作恰好有一个 provider 时返回 owner。"""
        providers = self.find_action_providers(action_name)
        return providers[0] if len(providers) == 1 else None

    def validate_arguments(self, client_id: str, action_name: str,
                           arguments: dict) -> tuple[bool, List[str]]:
        """校验动作参数Schema，返回(valid, errors)"""
        action = self.get_action(client_id, action_name)
        if not action:
            return False, [f"Action '{action_name}' not registered"]
        valid, errors = validate_schema(arguments, action.inputSchema)
        return valid, errors

    def check_risk_policy(self, client_id: str, action_name: str,
                          critical_enabled: bool = False) -> tuple[bool, str]:
        """检查风险策略，返回(allowed, reason)"""
        action = self.get_action(client_id, action_name)
        if not action:
            return False, "ACTION_NOT_FOUND"
        if action.riskLevel == RiskLevel.CRITICAL and not critical_enabled:
            return False, "ACTION_FORBIDDEN"
        return True, ""
