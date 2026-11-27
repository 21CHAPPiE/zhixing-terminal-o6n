"""One sentence → a short ordered action plan (AGENT_PLAN_ENABLED).

The LLM may return up to MAX_PLAN_STEPS whitelisted steps plus a one-line plan description.
Parsing here is strict and fail-closed: a plan with an unregistered action, a malformed step or
too many steps is rejected as a whole (nothing runs).  Execution lives in RuntimeContainer:
steps run one at a time and each one goes through the same provider lookup, schema validation
and confirmation rules as a single request; the first refusal, timeout or failure stops the rest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .agent_memory import STATUS_LABELS, env_flag

MAX_PLAN_STEPS = 3


def plan_enabled() -> bool:
    return env_flag("AGENT_PLAN_ENABLED", True)


class PlanRejected(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_steps(raw_steps: Any, allowed_actions: frozenset,
                max_steps: int = MAX_PLAN_STEPS) -> List[Tuple[str, Dict[str, Any]]]:
    """Validate the LLM's steps; returns [(actionName, arguments)] or raises PlanRejected."""
    if not isinstance(raw_steps, list):
        raise PlanRejected("INTENT_PLAN_INVALID", "动作计划格式不正确，整句没有执行")
    steps: List[Tuple[str, Dict[str, Any]]] = []
    for index, item in enumerate(raw_steps, start=1):
        if not isinstance(item, dict):
            raise PlanRejected("INTENT_PLAN_INVALID", f"计划第{index}步格式不正确，整句没有执行")
        name = str(item.get("actionName") or item.get("action_name") or "")
        if name not in allowed_actions:
            raise PlanRejected(
                "INTENT_PLAN_INVALID",
                f"计划第{index}步“{name or '空动作'}”不是当前已注册的动作，整句没有执行")
        arguments = item.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise PlanRejected("INTENT_PLAN_INVALID", f"计划第{index}步参数格式不正确，整句没有执行")
        # flood.runAnalysis already shows its range on success; an explicit showRange right after
        # it would need an analysis artifact the LLM cannot know.
        if name == "flood.showRange" and steps and steps[-1][0] == "flood.runAnalysis":
            continue
        # "显示淹没范围" with no analysis yet: the range only exists after an analysis, so the step
        # becomes flood.runAnalysis (a write: it is confirmed, then shows the range itself).
        if (name == "flood.showRange" and "analysis" not in arguments
                and "flood.runAnalysis" in allowed_actions):
            name = "flood.runAnalysis"
            arguments = {key: value for key, value in arguments.items() if key == "target"}
        steps.append((name, dict(arguments)))
    if len(steps) > max_steps:
        raise PlanRejected(
            "INTENT_PLAN_TOO_LONG",
            f"这句话包含{len(steps)}步操作，一次最多执行{max_steps}步，整句没有执行，请分开说")
    return steps


def step_label(action_name: str, arguments: Dict[str, Any]) -> str:
    target = arguments.get("target") if isinstance(arguments, dict) else None
    name = target.get("displayName", "") if isinstance(target, dict) else ""
    if action_name == "cesium.selectObject":
        return f"选中{name or '对象'}"
    if action_name == "ui.openPanel":
        return "打开淹没分析面板"
    if action_name == "flood.runAnalysis":
        return f"分析{name or '目标'}未来6小时淹没范围（需确认）"
    if action_name == "flood.showRange":
        return "显示淹没范围"
    if action_name == "ui.clearAnalysis":
        return "清除分析结果"
    return action_name


@dataclass
class PlanStep:
    action_name: str
    arguments: Dict[str, Any]
    provider_client_id: str
    label: str
    status: str = "planned"
    task_id: str = ""


@dataclass
class PlanRun:
    plan_id: str
    client_id: str
    session_id: str
    summary: str
    thought: str
    steps: List[PlanStep] = field(default_factory=list)
    index: int = 0
    state: str = "running"  # running | done | stopped
    stop_reason: str = ""

    @property
    def current(self) -> Optional[PlanStep]:
        return self.steps[self.index] if 0 <= self.index < len(self.steps) else None

    def stop(self, step_status: str, reason: str = "") -> None:
        step = self.current
        if step is not None:
            step.status = step_status
        for later in self.steps[self.index + 1:]:
            if later.status == "planned":
                later.status = "skipped"
        self.state = "stopped"
        self.stop_reason = reason

    def snapshot(self) -> Dict[str, Any]:
        return {
            "planId": self.plan_id,
            "summary": self.summary,
            "thought": self.thought,
            "state": self.state,
            "current": self.index + 1,
            "total": len(self.steps),
            "stopReason": self.stop_reason,
            "speech": self.speech(),
            "steps": [
                {"index": number, "actionName": step.action_name, "label": step.label,
                 "status": step.status, "statusLabel": STATUS_LABELS.get(step.status, step.status),
                 "taskId": step.task_id}
                for number, step in enumerate(self.steps, start=1)
            ],
        }

    def speech(self) -> str:
        labels = [step.label.replace("（需确认）", "") for step in self.steps]
        return f"共{len(labels)}步：" + "，再".join(labels) + "。"


__all__ = ["MAX_PLAN_STEPS", "PlanRejected", "PlanRun", "PlanStep", "parse_steps",
           "plan_enabled", "step_label"]
