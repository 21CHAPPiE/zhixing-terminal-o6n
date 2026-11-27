"""Controlled multi-turn conversation memory for the voice/intent chain (AGENT_MEMORY_ENABLED).

What it is: the last few turns of one terminal (user text, a short assistant reply, a text
summary of the actions and their outcome, and the object talked about), shown read-only to the
intent LLM so "那入库流量呢" / "刚才那个水库" keep referring to the same reservoir.

What it is not: an authorisation record.  Only text is stored — never audio, arguments,
confirmation ids or undo tokens — and every request still goes through the whitelist, schema
validation and confirmation rules.  A write that was confirmed earlier is never re-run from memory.

The terminal page and the business dashboard of the same terminal share one memory (the same
pair that shares read-only pointing context, see ContextStore.linked_contexts).  Memory is
cleared by "重新开始"/"清空记忆", by going to standby, and after AGENT_MEMORY_IDLE_S of silence.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .context_store import LINKED_CONTEXT_ROLES
from .fusion import normalize_control_text


def env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def env_number(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def memory_enabled() -> bool:
    return env_flag("AGENT_MEMORY_ENABLED", True)


# Whole-sentence commands (after the same filler/particle normalisation as 取消/继续).
MEMORY_RESET_PHRASES = frozenset({
    "重新开始", "从头开始", "清空记忆", "清除记忆", "清空对话", "清空上下文",
    "忘掉刚才的", "忘记刚才的", "忘掉刚才的对话", "忘记刚才的对话",
    "待机", "进入待机", "回到待机", "退出到待机", "退出系统",
})

SHARED_TERMINAL_KEY = "terminal"

STATUS_LABELS = {
    "planned": "计划中",
    "confirming": "待确认",
    "running": "执行中",
    "done": "已完成",
    "failed": "失败",
    "cancelled": "已取消",
    "expired": "确认超时未执行",
    "skipped": "未执行",
    "undone": "已撤销",
}


def is_memory_reset(text: str) -> bool:
    return normalize_control_text(text) in MEMORY_RESET_PHRASES


def memory_key(client_id: str, session_id: str, role: str) -> str:
    if role in LINKED_CONTEXT_ROLES:
        return SHARED_TERMINAL_KEY
    return f"{client_id}\x1f{session_id}"


@dataclass
class MemoryTurn:
    user: str
    reply: str = ""
    actions: List[Dict[str, str]] = field(default_factory=list)
    target: Optional[Dict[str, str]] = None

    def to_prompt(self) -> Dict[str, object]:
        item: Dict[str, object] = {"user": self.user}
        if self.reply:
            item["assistant"] = self.reply
        if self.actions:
            item["actions"] = [
                f"{action['label']}（{STATUS_LABELS.get(action['status'], action['status'])}）"
                for action in self.actions
            ]
        if self.target:
            item["object"] = self.target.get("displayName", "")
        return item


class ConversationMemory:
    def __init__(self, max_turns: int = 6, idle_timeout_s: float = 300.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.max_turns = max(1, int(max_turns))
        self.idle_timeout_s = float(idle_timeout_s)
        self._clock = clock
        self._turns: Dict[str, List[MemoryTurn]] = {}
        self._last_active: Dict[str, float] = {}
        self._lock = threading.RLock()

    @classmethod
    def from_env(cls) -> "ConversationMemory":
        return cls(max_turns=int(env_number("AGENT_MEMORY_MAX_TURNS", 6)),
                   idle_timeout_s=env_number("AGENT_MEMORY_IDLE_S", 300.0))

    def _expire(self, key: str) -> None:
        last = self._last_active.get(key)
        if last is not None and self._clock() - last > self.idle_timeout_s:
            self._turns.pop(key, None)
            self._last_active.pop(key, None)

    def turns(self, key: str) -> List[MemoryTurn]:
        with self._lock:
            self._expire(key)
            return list(self._turns.get(key, []))

    def prompt_view(self, key: str) -> List[Dict[str, object]]:
        return [turn.to_prompt() for turn in self.turns(key)]

    def last_target(self, key: str) -> Optional[Dict[str, str]]:
        for turn in reversed(self.turns(key)):
            if turn.target and turn.target.get("objectId"):
                return dict(turn.target)
        return None

    def add_turn(self, key: str, turn: MemoryTurn) -> MemoryTurn:
        with self._lock:
            self._expire(key)
            turn.user = turn.user[:120]
            turn.reply = turn.reply[:80]
            items = self._turns.setdefault(key, [])
            items.append(turn)
            del items[:-self.max_turns]
            self._last_active[key] = self._clock()
            return turn

    def touch(self, key: str) -> None:
        with self._lock:
            if key in self._turns:
                self._last_active[key] = self._clock()

    def clear(self, key: Optional[str] = None) -> None:
        with self._lock:
            if key is None:
                self._turns.clear()
                self._last_active.clear()
            else:
                self._turns.pop(key, None)
                self._last_active.pop(key, None)


__all__ = [
    "ConversationMemory", "MemoryTurn", "MEMORY_RESET_PHRASES", "SHARED_TERMINAL_KEY",
    "STATUS_LABELS", "env_flag", "env_number", "is_memory_reset", "memory_enabled", "memory_key",
]
