"""
MultimodalFusionEngine - 跨模态融合引擎

实现确定性上下文规则融合：
1. 手势先发生，语音在融合窗口内出现
2. 语音包含指代词（这里/那里/这个/这个区域/刚才那个）
3. 将指代词绑定到最近可靠的pointer target
4. 若无可靠对象，不猜测
5. 多候选对象时生成confirmation.request
6. 页面已锁定目标（握拳锁定，解除前有效）时，指代词优先解析到锁定目标
7. 同一台终端的终端页（负责语音）可以读取业务大屏的锁定目标和指向（只读，见
   ContextStore.linked_contexts）；本页自己的状态优先
"""

from __future__ import annotations

import re
import time
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .context_store import ContextStore, PointerTarget

logger = logging.getLogger(__name__)

# 指代词列表
DEICTIC_WORDS = [
    "这里", "那里", "这个", "那个", "这个区域", "那个区域",
    "刚才那个", "此处", "该区域", "该位置",
]

# 用户控制命令（优先于业务意图）
CONTROL_COMMANDS = {
    "取消": "cancel",
    "停一下": "cancel",
    "停止": "cancel",
    "不是这个": "correct",
    "不是这里": "correct",
    "不对": "correct",
    "重新选择": "correct",
    "撤销上一步": "undo",
    "撤销": "undo",
    "继续": "continue",
}

# 控制词只认整句：去掉标点空白、句首客套（好的/那就/请…）和句尾语气词（吧/了/啊…）后，
# 剩下的必须正好是上表中的一个指令短语。"帮我查一下取消的调度计划"这类正常句子不算。
_CONTROL_PUNCTUATION = re.compile(r"[\s，。！？、；：,.!?;:~～…\"'“”‘’（）()]+")
_CONTROL_LEADING_FILLER = re.compile(r"^(?:好的|好吧|好|嗯|那就|那|请|麻烦)+")
_CONTROL_TRAILING_PARTICLE = re.compile(r"(?:吧|啊|呀|了|哦|嘛)+$")


def normalize_control_text(text: str) -> str:
    compact = _CONTROL_PUNCTUATION.sub("", text or "")
    compact = _CONTROL_TRAILING_PARTICLE.sub("", compact)
    return _CONTROL_LEADING_FILLER.sub("", compact)


# "不对，……" / "不是，……"：以纠正词开头、后面还有内容的句子（语音识别常常没有逗号）。
_CORRECTION_WORDS = sorted(
    {cmd for cmd, action in CONTROL_COMMANDS.items() if action == "correct"} | {"不是"},
    key=len, reverse=True,
)
_CORRECTION_PREFIX = re.compile(
    r"^\s*(?:(?:%s)[\s，。！？、；：,.!?;:~～…]*)+" % "|".join(map(re.escape, _CORRECTION_WORDS))
)


def split_correction_prefix(text: str) -> Optional[str]:
    """Return the rest of a "不对，<新请求>" sentence, or None.

    A sentence that is itself a whole control command ("不对", "不是这里") returns None,
    so standalone corrections keep their existing behaviour.
    """
    if normalize_control_text(text) in CONTROL_COMMANDS:
        return None
    match = _CORRECTION_PREFIX.match(text or "")
    if not match:
        return None
    rest = (text or "")[match.end():].strip()
    return rest if _CONTROL_PUNCTUATION.sub("", rest) else None


# 最小置信度阈值
MIN_POINTER_CONFIDENCE = 0.5


@dataclass
class FusionResult:
    """融合结果"""
    success: bool
    intent: str = ""  # 业务意图 or control command
    is_control: bool = False  # 是否为控制命令
    resolved_target: Optional[PointerTarget] = None
    arguments: Dict[str, Any] = None
    confidence: float = 0.0
    needs_confirmation: bool = False
    error_code: str = ""
    error_message: str = ""
    # 目标的悬停卡片数据（水位、入库流量、数据来源等），由页面上报，回答状态时原样使用
    target_card: Optional[Dict[str, Any]] = None
    target_source: str = ""  # "locked" / "pointer" / "linked_locked" / "linked_pointer"

    def __post_init__(self):
        if self.arguments is None:
            self.arguments = {}


class MultimodalFusionEngine:
    """跨模态融合引擎"""

    def __init__(self, context_store: ContextStore, fusion_window_ms: float = 1500):
        self._context_store = context_store
        self._fusion_window_s = fusion_window_ms / 1000.0

    def fuse(self, client_id: str, speech_text: str, session_id: str = "",
             client_role: str = "") -> FusionResult:
        """
        融合语音文本与最近手势指向。

        Args:
            client_id: 客户端ID
            speech_text: 语音转写文本

        Returns:
            FusionResult: 融合结果
        """
        # 1. 先检查控制命令（优先级最高）
        control = self._match_control_command(speech_text)
        if control:
            return FusionResult(
                success=True,
                intent=control,
                is_control=True,
                confidence=1.0,
            )

        # 2. 检查是否包含指代词
        deictic = self._match_deictic_word(speech_text)
        if not deictic:
            # 无指代词，不需要融合
            return FusionResult(
                success=True,
                intent=speech_text,
                confidence=0.5,
            )

        own = self._context_store.get_context(client_id, session_id)
        linked = self._context_store.linked_contexts(client_id, session_id, client_role)

        # 3. 锁定目标：握拳锁定后一直有效，直到页面解除锁定（不受 1.5 秒窗口限制）
        for ctx, source in [(own, "locked"), *((peer, "linked_locked") for peer in linked)]:
            locked = ctx.locked_target
            if locked and locked.get("objectId") and locked.get("displayName"):
                logger.info(f"融合成功: 指代词'{deictic}' → 锁定目标'{locked['displayName']}' ({source})")
                return FusionResult(
                    success=True,
                    intent=speech_text,
                    resolved_target=PointerTarget(
                        object_id=locked["objectId"], object_type=locked.get("objectType", ""),
                        display_name=locked["displayName"], confidence=1.0),
                    arguments={
                        "objectId": locked["objectId"],
                        "objectType": locked.get("objectType", ""),
                        "displayName": locked["displayName"],
                    },
                    confidence=1.0,
                    target_card=dict(locked.get("card") or {}) or None,
                    target_source=source,
                )

        # 4. 最近的可靠指向：本页优先，其次同一终端的其他页面
        def usable(ctx):
            pointer = ctx.last_pointer
            return bool(pointer and pointer.confidence >= MIN_POINTER_CONFIDENCE
                        and pointer.object_id and pointer.display_name)

        chosen, source = (own, "pointer") if usable(own) else (None, "")
        if chosen is None:
            chosen = next((peer for peer in linked if usable(peer)), None)
            source = "linked_pointer" if chosen else ""
        if chosen is None:
            return FusionResult(
                success=False,
                error_code="FUSION_NO_TARGET",
                error_message=f"语音包含指代词'{deictic}'，但无可靠指向对象",
            )
        pointer = chosen.last_pointer

        # 5. 检查时间窗口
        pointer_age = time.time() - chosen.last_pointer_time
        if pointer_age > self._fusion_window_s:
            return FusionResult(
                success=False,
                error_code="FUSION_WINDOW_EXPIRED",
                error_message=f"手势指向已过期({pointer_age:.1f}s > {self._fusion_window_s}s窗口)",
            )

        # 6. 绑定指代词到pointer target
        logger.info(
            f"融合成功: 指代词'{deictic}' → 对象'{pointer.display_name}' "
            f"(confidence={pointer.confidence:.2f}, {source})"
        )
        hover = chosen.hover_target or {}
        card = hover.get("card") if hover.get("objectId") == pointer.object_id else None

        return FusionResult(
            success=True,
            intent=speech_text,
            resolved_target=pointer,
            arguments={
                "objectId": pointer.object_id,
                "objectType": pointer.object_type,
                "displayName": pointer.display_name,
            },
            confidence=pointer.confidence,
            needs_confirmation=len(pointer.candidates) > 1,
            target_card=dict(card) if card else None,
            target_source=source,
        )

    def _match_control_command(self, text: str) -> Optional[str]:
        """整句匹配控制命令：句子里只是出现"取消/不对/继续"等字样不算控制词。"""
        return CONTROL_COMMANDS.get(normalize_control_text(text))

    def _match_deictic_word(self, text: str) -> Optional[str]:
        """匹配指代词，返回匹配到的词"""
        for word in DEICTIC_WORDS:
            if word in text:
                return word
        return None

    @property
    def fusion_window_ms(self) -> float:
        return self._fusion_window_s * 1000
