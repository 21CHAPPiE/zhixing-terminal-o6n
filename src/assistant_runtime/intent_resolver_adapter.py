"""Adapter from fused speech to the repository's existing LLM client.

The adapter owns no model transport.  In production it lazily reuses
``apps.pc_driver.claude_chat.ClaudeChat``; tests and embedded hosts may inject
the same resolver interface.  Control commands are handled by FusionEngine
before this adapter is called.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple
from src.local_speech.streaming_tts import speech_summary

from .agent_plan import MAX_PLAN_STEPS, PlanRejected, parse_steps

logger = logging.getLogger(__name__)

FROZEN_ACTION_NAMES = frozenset({
    "cesium.selectObject",
    "ui.openPanel",
    "flood.runAnalysis",
    "flood.showRange",
    "ui.clearAnalysis",
})

SYYC_ACTION_NAMES = frozenset({
    "ui.navigate",
    "simulation.seek",
    "simulation.playback",
    "bim.inspectConflict",
    "bim.focus",
    "bim.camera",
    "dag.focus",
    "dag.step",
    "decision.inspect",
    "decision.applyV2",
})


# Voice-path LLM budget: observed latency is ~1-3 s; fail fast and let the user retry.
INTENT_LLM_TIMEOUT_S = 15.0
INTENT_LLM_MAX_RETRIES = 1


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, "") or default)
    except ValueError:
        return default
    return value if value >= 0 else default


@dataclass(frozen=True)
class IntentResolution:
    success: bool
    intent: str = ""
    action_name: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    error_code: str = ""
    error_message: str = ""
    # Set when the LLM decided the text isn't any registered business action
    # but produced a free-form conversational answer instead (general
    # knowledge questions, chit-chat). success stays False (no action was
    # invoked) but callers should treat a non-empty chat_reply as a normal
    # completion, not an error.
    chat_reply: str = ""
    speech: str = ""
    thought: str = ""
    # AGENT_PLAN_ENABLED: two or more ordered, already whitelisted steps (actionName, arguments).
    # action_name/arguments mirror the first step.  Empty for an ordinary single request.
    steps: Tuple[Tuple[str, Dict[str, Any]], ...] = ()
    plan: str = ""


class IntentResolverAdapter:
    """Resolve ordinary business text without creating a second LLM client."""

    def __init__(
        self,
        resolver: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        chat_client: Any = None,
    ) -> None:
        self._resolver = resolver
        self._chat_client = chat_client
        self._lock = threading.Lock()
        self.call_count = 0

    def resolve(self, text: str, context: Optional[Dict[str, Any]] = None) -> IntentResolution:
        self.call_count += 1
        resolved_context = context or {}
        supplied_actions = resolved_context.get("allowedActions") or []
        allowed_actions = frozenset(
            str(name) for name in supplied_actions
            if isinstance(name, str)
        ) or FROZEN_ACTION_NAMES
        try:
            syyc_resolution = self._resolve_syyc_rules(text, resolved_context, allowed_actions)
            if syyc_resolution is not None:
                return syyc_resolution
            with self._lock:
                raw = (
                    self._resolver(text, resolved_context)
                    if self._resolver is not None
                    else self._resolve_with_existing_chat(text, resolved_context, allowed_actions)
                )
            return self._normalise(
                raw, text, allowed_actions, plan_enabled=bool(resolved_context.get("planEnabled")))
        except PlanRejected as exc:
            return IntentResolution(
                success=False, intent=text, error_code=exc.code, error_message=exc.message)
        except Exception as exc:
            logger.warning("Intent resolution failed: %s", exc)
            detail = str(exc).strip()[:80]
            return IntentResolution(
                success=False,
                error_code="INTENT_RESOLUTION_FAILED",
                error_message=(
                    "大模型暂时没有响应，这句话没有执行，请稍后再说一遍"
                    + (f"（{detail}）" if detail else "")
                ),
            )

    def _resolve_with_existing_chat(
        self, text: str, context: Dict[str, Any], allowed_actions: frozenset[str]
    ) -> str:
        if self._chat_client is None:
            # Reuse the repository's configured Claude/DeepSeek transport.  It
            # is instantiated once per RuntimeContainer and never for controls.
            from apps.pc_driver.claude_chat import ClaudeChat

            self._chat_client = ClaudeChat(
                provider=os.getenv("CHAT_PROVIDER", "deepseek").strip().lower() or "deepseek"
            )
            self._bound_llm_call_time(self._chat_client)

        target = context.get("resolvedTarget") or None
        card = context.get("targetCard") or None
        card_rules = (
            "已融合目标附带的目标卡片数据与界面上该对象的悬停卡片是同一份数据；回答该对象的状态、水位、"
            "入库流量等问题时只能使用卡片中的数值和文字，不得编造或补充其他数值；某项为“暂无实时数据”时如实说明；"
            "卡片dataSource为“演示数据”（isDemo为true）时，chatReply和speech都必须说明这是演示数据。"
            f"\n目标卡片数据：{json.dumps(card, ensure_ascii=False)}"
        ) if card else ""
        memory_target = context.get("memoryTarget") or None
        if card and context.get("targetCardSource") == "memory" and memory_target:
            card_rules = (
                f"下面的目标卡片属于对话记忆中最近提到的对象“{memory_target.get('displayName', '')}”，"
                "用户省略对象追问它的状态时使用：" + card_rules)
        memory = context.get("conversationMemory") or []
        memory_rules = (
            "\n对话记忆（本终端最近几轮，只读，按时间顺序）："
            f"{json.dumps(memory, ensure_ascii=False)}"
            f"\n记忆中最近提到的对象：{json.dumps(memory_target, ensure_ascii=False)}"
            "\n记忆只用于理解省略和指代：用户没说对象（如“那入库流量呢”）或说“刚才那个”时，指记忆中最近提到的对象；"
            "需要该对象时，arguments.target按selectableTargets中的条目填写。"
            "记忆里的动作记录不是授权：不得因为记忆重复执行以前的动作，写操作一律重新确认。"
        ) if context.get("memoryEnabled") else ""
        plan_rules = (
            f"如果用户一句话按顺序要求做两到{MAX_PLAN_STEPS}件业务操作，返回steps数组（按执行顺序，"
            "每项{\"actionName\":\"...\",\"arguments\":{}}，actionName同样只能取白名单），"
            "并在plan中用一句话写计划说明；此时顶层actionName留空。只有一件事时不要返回steps。"
            "steps中arguments的写法：cesium.selectObject和flood.runAnalysis填"
            "{\"target\":selectableTargets中的对象(objectId、objectType、displayName)}；"
            "ui.openPanel只能打开淹没分析面板，填{\"panelId\":\"flood-analysis\"}，没有其他面板可开。"
            "“显示淹没范围”“分析淹没”都用flood.runAnalysis（完成后系统会自动显示淹没范围），"
            "不要单独安排flood.showRange。"
            "如果其中任何一步在白名单里做不到，不要返回steps，也不要只做一部分，"
            "在chatReply中说明哪一步做不到、可以怎么说。"
        ) if context.get("planEnabled") else ""
        action_list = ", ".join(sorted(allowed_actions))
        prompt = (
            "你是多模态业务意图适配器。只返回一个JSON对象，不要解释。"
            f"actionName只能是当前客户端已注册白名单动作之一或空字符串：{action_list}。"
            "arguments只填写从用户原文可确定的参数，不编造objectId、analysisId、"
            "confirmationId或分析结果。confidence取0到1。"
            "如果用户文本属于上述业务动作，按白名单填写actionName，chatReply和speech留空。"
            "否则actionName留空字符串，chatReply给出供界面显示的完整中文回答，"
            "speech另写五十字以内的简短朗读版。"
            "thought只写一两句理解与工具选择摘要，不要详细内部推理。"
            "speech和thought仅用于展示/播报，不得把它们放入arguments。"
            "连续上下文中的selectableTargets是当前页面可选中的对象（名称和别名）。用户文本来自语音识别，"
            "对象名可能是同音、近音或错别字（如“古县”即“古贤”）；请把它对应到列表中最接近的名称。"
            "要定位、跳转、选中或查看某个对象时用cesium.selectObject，arguments.target的objectId、"
            "objectType、displayName必须原样取自该列表；若有多个同样接近的对象，actionName留空并在chatReply中请用户选择。"
            f"{plan_rules}"
            f"{card_rules}"
            f"{memory_rules}"
            f"\n用户文本：{text}\n已融合目标：{json.dumps(target, ensure_ascii=False)}"
            f"\n连续上下文：{json.dumps(context.get('pageContext') or {}, ensure_ascii=False)}"
            "\n返回格式：{\"intent\":\"...\",\"actionName\":\"...\","
            "\"arguments\":{},\"confidence\":0.0,\"chatReply\":\"...\","
            "\"speech\":\"...\",\"thought\":\"...\""
            + (",\"plan\":\"...\",\"steps\":[]" if plan_rules else "") + "}"
        )
        # The raw chat history stays empty on purpose: every prompt carries the full page context,
        # so replaying old prompts would be slow and stale.  Multi-turn memory is the bounded,
        # text-only conversationMemory above (AGENT_MEMORY_ENABLED), owned by RuntimeContainer.
        if hasattr(self._chat_client, "clear_history"):
            self._chat_client.clear_history()
        # deepseek-v4-flash is a reasoning model: at max_tokens=300 it can spend
        # its entire budget on chain-of-thought and never emit the final JSON
        # text block. Give it enough headroom to think and still answer.
        response = self._chat_client.chat(prompt, max_tokens=1024)
        if not response:
            detail = getattr(self._chat_client, "last_error", None) or "empty LLM response"
            raise RuntimeError(detail)
        return response

    @staticmethod
    def _bound_llm_call_time(chat_client: Any) -> None:
        """The SDK default (600 s, 2 retries) would freeze the voice turn for minutes."""
        client = getattr(chat_client, "client", None)
        if client is None or not hasattr(client, "with_options"):
            return
        chat_client.client = client.with_options(
            timeout=_env_float("INTENT_LLM_TIMEOUT_S", INTENT_LLM_TIMEOUT_S),
            max_retries=int(_env_float("INTENT_LLM_MAX_RETRIES", INTENT_LLM_MAX_RETRIES)),
        )

    @staticmethod
    def _normalise(
        raw: Any, original_text: str,
        allowed_actions: frozenset[str] = FROZEN_ACTION_NAMES,
        plan_enabled: bool = False,
    ) -> IntentResolution:
        if isinstance(raw, IntentResolution):
            return raw
        if isinstance(raw, str):
            match = re.search(r"\{[\s\S]*\}", raw)
            if not match:
                raise ValueError("intent resolver did not return JSON")
            raw = json.loads(match.group(0))
        if not isinstance(raw, dict):
            raise TypeError("intent resolver result must be a mapping")

        thought = raw.get("thought", "")[:180] if isinstance(raw.get("thought"), str) else ""
        raw_steps = raw.get("steps")
        if plan_enabled and isinstance(raw_steps, list) and raw_steps:
            steps = parse_steps(raw_steps, allowed_actions)
            if len(steps) >= 2:
                plan = raw.get("plan") if isinstance(raw.get("plan"), str) else ""
                return IntentResolution(
                    success=True,
                    intent=str(raw.get("intent") or original_text),
                    action_name=steps[0][0],
                    arguments=dict(steps[0][1]),
                    confidence=max(0.0, min(1.0, float(raw.get("confidence", 0.0) or 0.0))),
                    thought=thought,
                    steps=tuple(steps),
                    plan=plan.strip()[:120],
                )
            if steps and not raw.get("actionName"):
                # A one-step "plan" is an ordinary single request.
                raw = {**raw, "actionName": steps[0][0], "arguments": steps[0][1]}
        action_name = str(raw.get("actionName") or raw.get("action_name") or "")
        if action_name not in allowed_actions:
            chat_reply = str(raw.get("chatReply") or raw.get("chat_reply") or "").strip()
            if chat_reply:
                return IntentResolution(
                    success=False,
                    intent=str(raw.get("intent") or original_text),
                    error_code="INTENT_NOT_ACTIONABLE",
                    error_message="现有意图解析未解析出冻结动作",
                    chat_reply=chat_reply,
                    speech=speech_summary(chat_reply, raw.get("speech")),
                    thought=raw.get("thought", "")[:180] if isinstance(raw.get("thought"), str) else "",
                )
            return IntentResolution(
                success=False,
                intent=str(raw.get("intent") or original_text),
                error_code="INTENT_NOT_ACTIONABLE",
                error_message="现有意图解析未解析出冻结动作",
            )
        arguments = raw.get("arguments") or {}
        if not isinstance(arguments, dict):
            raise TypeError("intent arguments must be an object")
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.0))))
        return IntentResolution(
            success=True,
            intent=str(raw.get("intent") or original_text),
            action_name=action_name,
            arguments=dict(arguments),
            confidence=confidence,
        )

    @staticmethod
    def _resolve_syyc_rules(
        text: str, context: Dict[str, Any], allowed_actions: frozenset[str]
    ) -> Optional[IntentResolution]:
        """Safe deterministic fallback for the registered SYYC action profile."""
        if not (allowed_actions & SYYC_ACTION_NAMES):
            return None
        compact = re.sub(r"\s+", "", text or "")
        page_context = context.get("pageContext") or {}
        target = context.get("resolvedTarget") or page_context.get("selectedObject") or {}

        candidates = []
        if re.search(r"就用推荐|采用推荐|确认V2|执行V2|切换V2", compact, re.I):
            candidates.append(("decision.applyV2", {"planVersion": "V2", "yardId": "Y-A01"}, 0.98))
        elif re.search(r"推荐.*堆场|哪个堆场|建议堆场|推荐方案", compact):
            candidates.append(("decision.inspect", {"componentId": page_context.get("selectedComponent") or "W03"}, 0.96))
        elif re.search(r"W03", compact, re.I) and re.search(r"检查|查看|阻塞|冲突|堆场", compact):
            candidates.append(("bim.inspectConflict", {"componentId": "W03", "yardId": "Y-B04"}, 0.98))
        elif re.search(r"放大|靠近|拉近", compact):
            candidates.append(("bim.camera", {"motion": "ZOOM", "amount": 1.18, "targetId": target.get("objectId", "")}, 0.94))
        elif re.search(r"缩小|拉远", compact):
            candidates.append(("bim.camera", {"motion": "ZOOM", "amount": 0.82}, 0.94))
        elif re.search(r"旋转|转一下|顺时针", compact):
            candidates.append(("bim.camera", {"motion": "ROTATE", "amount": 0.22}, 0.94))
        elif re.search(r"任务网络|DAG|依赖图", compact, re.I):
            candidates.append(("ui.navigate", {"page": "task-network"}, 0.96))
        elif re.search(r"甘特|计划调度|排程", compact):
            candidates.append(("ui.navigate", {"page": "gantt"}, 0.96))
        elif re.search(r"BIM|三维|模型", compact, re.I):
            candidates.append(("ui.navigate", {"page": "bim"}, 0.95))
        elif re.search(r"决策|分析", compact):
            candidates.append(("ui.navigate", {"page": "analysis"}, 0.95))
        elif re.search(r"暂停", compact):
            candidates.append(("simulation.playback", {"command": "pause"}, 0.98))
        elif re.search(r"继续播放|开始播放|播放仿真", compact):
            candidates.append(("simulation.playback", {"command": "play"}, 0.98))
        elif target.get("objectId") and re.search(r"查看|选择|定位|聚焦|这个|这里", compact):
            candidates.append(("bim.focus", {"resourceId": target["objectId"]}, 0.93))

        for action_name, arguments, confidence in candidates:
            if action_name in allowed_actions:
                return IntentResolution(
                    success=True,
                    intent=text,
                    action_name=action_name,
                    arguments=arguments,
                    confidence=confidence,
                )
        if candidates:
            return IntentResolution(
                success=False,
                intent=text,
                error_code="INTENT_NOT_ACTIONABLE",
                error_message="意图对应动作未在当前客户端白名单注册",
            )
        return None


__all__ = [
    "FROZEN_ACTION_NAMES", "SYYC_ACTION_NAMES", "IntentResolution", "IntentResolverAdapter"
]
