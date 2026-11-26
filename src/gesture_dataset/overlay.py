#!/usr/bin/env python3
"""
overlay.py — OpenCV 覆盖层 UI。

在采集画面上绘制状态信息、按键说明、关键点等。
不依赖额外 GUI 框架，只使用 cv2.putText / cv2.rectangle。
"""

from __future__ import annotations
from typing import List, Optional, Dict, Any, Tuple
import numpy as np
import cv2

from .schema import (
    LABELS,
    MODE_SINGLE,
    MODE_BOTH_SAME,
    TrackedHand,
)
from .clip_recorder import (
    ClipRecorder,
    STATE_IDLE,
    STATE_COUNTDOWN,
    STATE_RECORDING,
    STATE_VALIDATING,
)

# ── 颜色 (BGR) ─────────────────────────────────────────────────────────────────
COLOR_WHITE = (255, 255, 255)
COLOR_GREEN = (0, 255, 0)
COLOR_RED = (0, 0, 255)
COLOR_YELLOW = (0, 255, 255)
COLOR_CYAN = (255, 255, 0)
COLOR_GRAY = (128, 128, 128)
COLOR_BLACK = (0, 0, 0)
COLOR_BLUE = (255, 100, 0)
COLOR_MAGENTA = (255, 0, 255)


def draw_overlay(frame: np.ndarray, recorder: ClipRecorder,
                 tracked_hands: List[TrackedHand],
                 writer_queue_size: int,
                 fps: float,
                 config: Any = None) -> np.ndarray:
    """
    在帧上绘制采集 UI。

    Args:
        frame: BGR 帧
        recorder: ClipRecorder 实例
        tracked_hands: 当前帧 TrackedHand 列表
        writer_queue_size: 写盘队列长度
        fps: 当前 FPS
        config: CollectorConfig

    Returns:
        修改后的帧
    """
    h, w = frame.shape[:2]

    # ── 半透明背景条 ────────────────────────────────────────────────────────────
    overlay = frame.copy()
    cv2.rectangle(overlay, (0, 0), (w, 140), COLOR_BLACK, -1)
    cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)

    # ── 第一行: 标签 / 模式 / 状态 ─────────────────────────────────────────────────
    label_name = LABELS.get(recorder.label_id, "none_selected")
    line1 = f"Label: [{recorder.label_id}] {label_name}  |  Mode: {recorder.mode}  |  State: {recorder.state}"
    cv2.putText(frame, line1, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, COLOR_WHITE, 1)

    # ── 第二行: 目标 track / 可见 track ──────────────────────────────────────────
    visible_ids = [str(th.stable_track_id) for th in tracked_hands]
    target_str = str(recorder._target_track_id) if recorder._target_track_id is not None else "auto"
    line2 = f"Target: {target_str}  |  Visible: [{', '.join(visible_ids)}]  |  FPS: {fps:.1f}  |  Queue: {writer_queue_size}"
    cv2.putText(frame, line2, (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.55, COLOR_CYAN, 1)

    # ── 第三行: clip 信息 ─────────────────────────────────────────────────────────
    if recorder.state in (STATE_COUNTDOWN, STATE_RECORDING):
        n_frames = len(recorder._frames)
        valid_frames = sum(1 for f in recorder._frames if f.valid)
        amb_frames = sum(1 for f in recorder._frames if f.ambiguous)
        min_frames = config.min_valid_frames if config else 15
        total = max(getattr(recorder, "_sample_attempts", 0), n_frames, 1)
        max_ambiguous = config.max_ambiguous_ratio if config else 0.10
        max_lost = config.max_lost_frames if config else 3
        eligible = (valid_frames >= min_frames and valid_frames / total >=
                    (config.min_valid_frame_ratio if config else 0.8) and
                    amb_frames / total <= max_ambiguous and
                    getattr(recorder, "_max_lost_a", 0) <= max_lost and
                    (recorder.mode != MODE_BOTH_SAME or
                     getattr(recorder, "_max_lost_b", 0) <= max_lost))
        line3 = (f"Frames:{n_frames} Valid:{valid_frames} Amb:{amb_frames} "
                 f"Need:>={min_frames} Eligible:{'YES' if eligible else 'NO'}")
        color = COLOR_GREEN if eligible else COLOR_YELLOW
        cv2.putText(frame, line3, (10, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 1)
    elif recorder.state == STATE_IDLE:
        last = recorder.last_result
        if last and "metadata" in last:
            meta = last["metadata"]
            status_color = COLOR_GREEN if meta.status == "saved" else COLOR_RED
            line3 = f"Last: {meta.status} | {meta.sample_id[:8]}... | {meta.rejection_reason}"
            cv2.putText(frame, line3, (10, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.55, status_color, 1)
        else:
            cv2.putText(frame, "Press S to start | 0-7 select label", (10, 75),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, COLOR_GRAY, 1)
    elif recorder.state == STATE_VALIDATING:
        cv2.putText(frame, "VALIDATING...", (10, 75), cv2.FONT_HERSHEY_SIMPLEX, 0.55, COLOR_YELLOW, 1)

    # ── 第四行: person/session ───────────────────────────────────────────────────
    line4 = f"Person: {recorder.person_id}  |  Session: {recorder.session_id}  |  Pipeline: {recorder.source_pipeline}"
    cv2.putText(frame, line4, (10, 100), cv2.FONT_HERSHEY_SIMPLEX, 0.5, COLOR_GRAY, 1)

    # ── 第五行: 倒计时/进度 ──────────────────────────────────────────────────────
    if recorder.state == STATE_COUNTDOWN:
        remaining = recorder.remaining_countdown()
        cv2.putText(frame, f"COUNTDOWN: {remaining:.1f}s", (10, 125),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, COLOR_YELLOW, 2)
    elif recorder.state == STATE_RECORDING:
        progress = recorder.recording_progress()
        bar_w = int(w * 0.3)
        bar_x = 10
        bar_y = 118
        cv2.rectangle(frame, (bar_x, bar_y), (bar_x + bar_w, bar_y + 12), COLOR_GRAY, -1)
        cv2.rectangle(frame, (bar_x, bar_y), (bar_x + int(bar_w * progress), bar_y + 12), COLOR_GREEN, -1)
        cv2.putText(frame, f"REC {progress*100:.0f}%", (bar_x + bar_w + 10, bar_y + 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, COLOR_GREEN, 1)

    # ── 每只手的 track 信息 ───────────────────────────────────────────────────────
    for i, th in enumerate(tracked_hands):
        y_pos = 160 + i * 80
        if y_pos > h - 100:
            break

        # 手框
        x1, y1, x2, y2 = th.bbox
        box_color = COLOR_GREEN if th.stable_track_id == recorder._target_track_id else COLOR_CYAN
        if th.ambiguous:
            box_color = COLOR_RED
        cv2.rectangle(frame, (int(x1), int(y1)), (int(x2), int(y2)), box_color, 2)

        # track_id 标签
        hand_label = "L" if th.detected_handedness == 0 else ("R" if th.detected_handedness == 1 else "?")
        track_text = f"ID:{th.stable_track_id} {hand_label} lost:{th.lost_count}"
        if th.ambiguous:
            track_text += " [AMBIGUOUS]"
        cv2.putText(frame, track_text, (int(x1), int(y1) - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, box_color, 1)

        # 关键点
        if th.landmarks is not None and th.landmarks.shape[0] >= 21:
            kp_color = COLOR_MAGENTA if th.stable_track_id == recorder._target_track_id else COLOR_YELLOW
            for kp in th.landmarks:
                if len(kp) >= 2 and np.isfinite(kp[0]) and np.isfinite(kp[1]):
                    cv2.circle(frame, (int(kp[0]), int(kp[1])), 3, kp_color, -1)

        # 最低分和平均分
        if th.scores is not None and len(th.scores) > 0:
            s = np.asarray(th.scores)
            valid_s = s[np.isfinite(s)]
            if len(valid_s) > 0:
                min_s = float(np.min(valid_s))
                avg_s = float(np.mean(valid_s))
                score_text = f"min:{min_s:.2f} avg:{avg_s:.2f}"
                cv2.putText(frame, score_text, (int(x1), int(y2) + 15),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, COLOR_GRAY, 1)

    # ── 按键说明 ──────────────────────────────────────────────────────────────────
    keys = [
        "0-7: select label",
        "S: start  | Space: pause/resume",
        "Tab: switch target  | B: toggle mode",
        "D: discard  | R: re-record last",
        "M: mark ambiguous  | Q/Esc: quit",
    ]
    y0 = h - len(keys) * 20 - 10
    overlay2 = frame.copy()
    cv2.rectangle(overlay2, (0, y0 - 5), (300, h), COLOR_BLACK, -1)
    cv2.addWeighted(overlay2, 0.5, frame, 0.5, 0, frame)
    for i, k in enumerate(keys):
        cv2.putText(frame, k, (10, y0 + i * 20 + 15),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, COLOR_WHITE, 1)

    return frame
