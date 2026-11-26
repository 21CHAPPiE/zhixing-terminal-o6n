#!/usr/bin/env python3
"""
quality.py — 数据质量校验。

检查 clip 的关键点 shape、NaN/Inf、有效帧比例、ambiguous 比例等。
"""

from __future__ import annotations
from typing import List, Tuple, Optional
import numpy as np

from .schema import (
    TrackedHand,
    CollectorConfig,
    DEFAULT_CONFIG,
    NUM_KEYPOINTS,
)


class QualityResult:
    """质量校验结果。"""
    __slots__ = ("passed", "reasons", "valid_frame_count",
                 "ambiguous_frame_count", "total_frames")

    def __init__(self):
        self.passed: bool = True
        self.reasons: List[str] = []
        self.valid_frame_count: int = 0
        self.ambiguous_frame_count: int = 0
        self.total_frames: int = 0

    def fail(self, reason: str):
        self.passed = False
        self.reasons.append(reason)

    def __repr__(self):
        status = "PASS" if self.passed else "FAIL"
        return f"QualityResult({status}, reasons={self.reasons})"


def check_frame_quality(hand: TrackedHand) -> bool:
    """检查单帧关键点数据是否有效。"""
    lm = hand.landmarks
    if lm is None or not isinstance(lm, np.ndarray):
        return False
    if lm.shape != (NUM_KEYPOINTS, 3):
        return False
    if not np.all(np.isfinite(lm)):
        return False
    if hand.scores is not None:
        scores = np.asarray(hand.scores)
        if scores.shape != (NUM_KEYPOINTS,) or not np.all(np.isfinite(scores)):
            return False
    # 检查手腕坐标是否有效
    if not np.all(np.isfinite(hand.wrist)):
        return False
    return True


def validate_clip(frames: List[TrackedHand],
                  label_id: int,
                  config: CollectorConfig = DEFAULT_CONFIG,
                  person_id: str = "",
                  session_id: str = "",
                  sample_attempts: Optional[int] = None) -> QualityResult:
    """
    校验整个 clip 的质量。

    Args:
        frames: 该 clip 的所有 TrackedHand 帧
        label_id: 标签 ID
        config: 配置

    Returns:
        QualityResult
    """
    result = QualityResult()
    result.total_frames = max(len(frames), sample_attempts or 0)

    # 1. 标签合法
    if label_id < 0 or label_id > 7:
        result.fail(f"invalid_label_id:{label_id}")
    if not str(person_id).strip():
        result.fail("empty_person_id")
    if not str(session_id).strip():
        result.fail("empty_session_id")

    # 2. 帧数 > 0
    if result.total_frames == 0:
        result.fail("no_frames")
        return result

    # 3. 逐帧检查
    valid_count = 0
    ambiguous_count = 0
    nan_inf_count = 0
    shape_error_count = 0

    for i, hand in enumerate(frames):
        if hand.lost_count > 0 or not hand.valid:
            continue  # 丢失帧不计入有效
        if not check_frame_quality(hand):
            if hand.landmarks is not None and isinstance(hand.landmarks, np.ndarray):
                if hand.landmarks.shape != (NUM_KEYPOINTS, 3):
                    shape_error_count += 1
                else:
                    nan_inf_count += 1
            continue
        valid_count += 1
        if hand.ambiguous:
            ambiguous_count += 1

    result.valid_frame_count = valid_count
    result.ambiguous_frame_count = ambiguous_count

    # 4. shape 错误
    if shape_error_count > 0:
        result.fail(f"shape_errors:{shape_error_count}")

    # 5. NaN/Inf
    if nan_inf_count > 0:
        result.fail(f"nan_inf_frames:{nan_inf_count}")

    # 6. 最少有效帧
    if valid_count < config.min_valid_frames:
        result.fail(f"insufficient_valid_frames:{valid_count}<{config.min_valid_frames}")

    # 7. 有效帧比例
    valid_ratio = valid_count / result.total_frames if result.total_frames > 0 else 0.0
    if valid_ratio < config.min_valid_frame_ratio:
        result.fail(f"low_valid_ratio:{valid_ratio:.2f}")

    # 8. ambiguous 比例
    amb_ratio = ambiguous_count / result.total_frames if result.total_frames > 0 else 0.0
    if amb_ratio > config.max_ambiguous_ratio:
        result.fail(f"high_ambiguous_ratio:{amb_ratio:.2f}>{config.max_ambiguous_ratio}")

    return result


def compute_dominant_handedness(frames: List[TrackedHand]) -> Tuple[int, str]:
    """
    计算片段中出现最多的 handedness。

    Returns:
        (dominant_handedness, source_str)
    """
    from collections import Counter
    counter = Counter()
    source = "unknown"
    for hand in frames:
        if hand.detected_handedness in (0, 1):
            counter[hand.detected_handedness] += 1
            source = hand.handedness_source
    if not counter:
        return -1, "unknown"
    return counter.most_common(1)[0][0], source
