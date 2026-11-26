#!/usr/bin/env python3
"""
clip_recorder.py — 片段录制逻辑。

管理 COUNTDOWN → RECORDING → VALIDATING → SAVED/REJECTED 状态机。
每个 clip 默认录制 1.5 秒，目标 15Hz。
"""

from __future__ import annotations
from typing import List, Optional, Dict, Tuple
import time
import uuid
import logging
import numpy as np

from .schema import (
    TrackedHand,
    ClipMetadata,
    CollectorConfig,
    DEFAULT_CONFIG,
    LABELS,
    MODE_SINGLE,
    MODE_BOTH_SAME,
    COLLECTOR_VERSION,
)
from .quality import validate_clip, compute_dominant_handedness

logger = logging.getLogger(__name__)

# ── 状态机 ─────────────────────────────────────────────────────────────────────
STATE_IDLE = "IDLE"
STATE_COUNTDOWN = "COUNTDOWN"
STATE_RECORDING = "RECORDING"
STATE_VALIDATING = "VALIDATING"
STATE_SAVED = "SAVED"
STATE_REJECTED = "REJECTED"


class ClipRecorder:
    """
    单个 clip 录制器。

    负责采集一个短片段内的关键点帧，并在录制结束后进行质量校验。
    """

    def __init__(self, config: CollectorConfig = DEFAULT_CONFIG):
        self.cfg = config
        self.state: str = STATE_IDLE
        self.label_id: int = -1
        self.mode: str = MODE_SINGLE
        self.person_id: str = ""
        self.session_id: str = ""
        self.source_pipeline: str = ""
        self.camera_id: int = 0
        self.camera_width: int = config.camera_width
        self.camera_height: int = config.camera_height
        self.camera_fps: int = config.camera_fps
        self.input_mirrored: bool = False
        self.coordinate_space: str = "user_mirror"

        # 录制数据
        self._frames: List[TrackedHand] = []
        self._target_track_id: Optional[int] = None
        self._clip_id: str = ""
        self._group_id: str = ""
        self._start_time: float = 0.0
        self._countdown_end: float = 0.0
        self._recording_end: float = 0.0
        self._sample_interval: float = 1.0 / config.sample_hz
        self._last_sample_time: float = 0.0

        # both_same 模式下第二只手的数据
        self._frames_b: List[TrackedHand] = []
        self._target_track_id_b: Optional[int] = None

        # 录制结果
        self.last_result: Optional[Dict] = None

        # 手动 ambiguous 标记（调试用）
        self._manual_ambiguous: bool = False
        self._sample_attempts: int = 0
        self._lost_run_a: int = 0
        self._lost_run_b: int = 0
        self._max_lost_a: int = 0
        self._max_lost_b: int = 0
        self._paused_at: Optional[float] = None

    def reset(self):
        """重置到 IDLE 状态。"""
        self.state = STATE_IDLE
        self.label_id = -1
        self._frames = []
        self._frames_b = []
        self._target_track_id = None
        self._target_track_id_b = None
        self._clip_id = ""
        self._group_id = ""
        self._start_time = 0.0
        self._countdown_end = 0.0
        self._recording_end = 0.0
        self._last_sample_time = 0.0
        self._manual_ambiguous = False
        self._sample_attempts = 0
        self._lost_run_a = self._lost_run_b = 0
        self._max_lost_a = self._max_lost_b = 0
        self._paused_at = None

    def set_label(self, label_id: int):
        """设置当前标签。"""
        if label_id not in LABELS:
            logger.warning("Invalid label_id: %s", label_id)
            return
        self.label_id = label_id

    def set_mode(self, mode: str):
        """设置采集模式。"""
        if mode in (MODE_SINGLE, MODE_BOTH_SAME):
            self.mode = mode

    def set_target_track(self, track_id: int):
        """设置 single 模式下的目标 track_id。"""
        self._target_track_id = track_id

    def start_countdown(self, now: float = None):
        """开始倒计时。"""
        if self.label_id < 0:
            logger.warning("Cannot start: no label selected")
            return
        now = time.monotonic() if now is None else now
        self.state = STATE_COUNTDOWN
        self._countdown_end = now + self.cfg.countdown_seconds
        self._recording_end = self._countdown_end + self.cfg.clip_seconds
        self._start_time = now
        self._clip_id = str(uuid.uuid4())
        self._group_id = str(uuid.uuid4())
        self._frames = []
        self._frames_b = []
        self._last_sample_time = 0.0
        self._sample_attempts = 0
        self._lost_run_a = self._lost_run_b = 0
        self._max_lost_a = self._max_lost_b = 0
        logger.info("COUNTDOWN started, clip_id=%s, label=%d", self._clip_id, self.label_id)

    def pause(self, now: float = None):
        if self.is_recording() and self._paused_at is None:
            self._paused_at = time.monotonic() if now is None else now

    def resume(self, now: float = None):
        if self._paused_at is None:
            return
        now = time.monotonic() if now is None else now
        shift = max(0.0, now - self._paused_at)
        self._countdown_end += shift
        self._recording_end += shift
        self._last_sample_time += shift
        self._paused_at = None

    def discard(self):
        """丢弃当前 clip。"""
        self.reset()

    def is_recording(self) -> bool:
        return self.state in (STATE_COUNTDOWN, STATE_RECORDING)

    def remaining_countdown(self, now: float = None) -> float:
        """剩余倒计时秒数。"""
        if self.state != STATE_COUNTDOWN:
            return 0.0
        now = time.monotonic() if now is None else now
        return max(0.0, self._countdown_end - now)

    def recording_progress(self, now: float = None) -> float:
        """录制进度 0~1。"""
        if self.state != STATE_RECORDING:
            return 0.0
        now = time.monotonic() if now is None else now
        total = self.cfg.clip_seconds
        elapsed = now - self._countdown_end
        return min(1.0, elapsed / total) if total > 0 else 0.0

    def add_manual_ambiguous(self):
        """手动标记当前帧为 ambiguous（调试）。"""
        self._manual_ambiguous = True

    def on_frame(self, tracked_hands: List[TrackedHand],
                 now: float = None) -> Optional[List[Dict]]:
        """
        每帧调用。返回 None 或 list of {arrays, metadata}（待写盘）。

        Args:
            tracked_hands: 当前帧 TrackManager 输出的 TrackedHand 列表
            now: 当前时间

        Returns:
            None（继续录制中）或 List[Dict]（录制结束，包含 arrays 和 metadata）
        """
        now = time.monotonic() if now is None else now
        if self._paused_at is not None:
            return None

        # 状态机推进
        if self.state == STATE_COUNTDOWN:
            if now >= self._countdown_end:
                self.state = STATE_RECORDING
                self._last_sample_time = self._countdown_end - self._sample_interval
                logger.info("RECORDING started")
            else:
                return None  # 倒计时中不采样

        if self.state != STATE_RECORDING:
            return None

        # 采样控制
        if (now - self._last_sample_time) < self._sample_interval:
            return None
        self._last_sample_time = now
        self._sample_attempts += 1

        # single 模式：只记录目标 track
        if self.mode == MODE_SINGLE:
            target_hand = None
            for th in tracked_hands:
                if th.stable_track_id == self._target_track_id:
                    target_hand = th
                    break

            if target_hand is not None:
                self._lost_run_a = 0
                if self._manual_ambiguous:
                    target_hand.ambiguous = True
                    self._manual_ambiguous = False
                self._frames.append(target_hand)
            else:
                self._lost_run_a += 1
                self._max_lost_a = max(self._max_lost_a, self._lost_run_a)
                logger.debug("Target track %s not found in frame", self._target_track_id)

        elif self.mode == MODE_BOTH_SAME:
            # 首次同时可见时锁定两条 ID，之后分别统计每只手的采样与丢失，绝不换轨。
            if (self._target_track_id is None or self._target_track_id_b is None) and len(tracked_hands) >= 2:
                locked = sorted(hand.stable_track_id for hand in tracked_hands[:2])
                if self._target_track_id in locked:
                    self._target_track_id_b = next(
                        track_id for track_id in locked if track_id != self._target_track_id)
                else:
                    self._target_track_id, self._target_track_id_b = locked
            hand_a = next((hand for hand in tracked_hands
                           if hand.stable_track_id == self._target_track_id), None)
            hand_b = next((hand for hand in tracked_hands
                           if hand.stable_track_id == self._target_track_id_b), None)
            if self._manual_ambiguous:
                if hand_a is not None:
                    hand_a.ambiguous = True
                if hand_b is not None:
                    hand_b.ambiguous = True
                self._manual_ambiguous = False
            if hand_a is not None:
                self._lost_run_a = 0
                self._frames.append(hand_a)
            else:
                self._lost_run_a += 1
            if hand_b is not None:
                self._lost_run_b = 0
                self._frames_b.append(hand_b)
            else:
                self._lost_run_b += 1
            if hand_a is None or hand_b is None:
                logger.debug("Both_same: one or both locked tracks lost")
            self._max_lost_a = max(self._max_lost_a, self._lost_run_a)
            self._max_lost_b = max(self._max_lost_b, self._lost_run_b)

        # 检查录制是否结束
        if now >= self._recording_end:
            return self._finish_recording(now)

        return None

    def _finish_recording(self, now: float) -> List[Dict]:
        """结束录制，进行质量校验。"""
        self.state = STATE_VALIDATING
        results = []

        # single 模式
        if self.mode == MODE_SINGLE:
            result = self._validate_and_pack(
                self._frames, self._target_track_id, self._max_lost_a)
            results.append(result)
        elif self.mode == MODE_BOTH_SAME:
            result_a = self._validate_and_pack(
                self._frames, self._target_track_id, self._max_lost_a)
            result_b = self._validate_and_pack(
                self._frames_b, self._target_track_id_b, self._max_lost_b)
            if (result_a["metadata"].status != "saved" or
                    result_b["metadata"].status != "saved"):
                for item in (result_a, result_b):
                    meta = item["metadata"]
                    meta.status = "rejected"
                    if "paired_hand_invalid" not in meta.rejection_reason:
                        meta.rejection_reason = "; ".join(filter(
                            None, (meta.rejection_reason, "paired_hand_invalid")))
            results.append(result_a)
            results.append(result_b)

        # 重置到 IDLE
        self.last_result = results[-1] if results else None
        self.state = STATE_IDLE
        self._frames = []
        self._frames_b = []
        return results

    def _validate_and_pack(self, frames: List[TrackedHand],
                           track_id: int, max_lost_run: int) -> Dict:
        """校验并打包单个样本。"""
        from .writer import arrays_from_frames

        # 质量校验
        qr = validate_clip(
            frames, self.label_id, self.cfg, self.person_id, self.session_id,
            sample_attempts=self._sample_attempts)
        if max_lost_run > self.cfg.max_lost_frames:
            qr.fail(f"target_lost:{max_lost_run}>{self.cfg.max_lost_frames}")

        # 计算 dominant handedness
        dom_hand, hand_source = compute_dominant_handedness(frames)

        # 生成 sample_id
        sample_id = str(uuid.uuid4())

        # 实际采样率
        n = len(frames)
        duration = self.cfg.clip_seconds
        actual_hz = n / duration if duration > 0 else 0.0

        if qr.passed:
            status = "saved"
            reason = ""
        else:
            status = "rejected"
            reason = "; ".join(qr.reasons)

        # 打包数组
        arrays = arrays_from_frames(frames, None, self.cfg)

        metadata = ClipMetadata(
            sample_id=sample_id,
            group_id=self._group_id,
            clip_id=self._clip_id,
            label_id=self.label_id,
            label_name=LABELS.get(self.label_id, "unknown"),
            person_id=self.person_id,
            session_id=self.session_id,
            collection_mode=self.mode,
            stable_track_id=track_id if track_id is not None else -1,
            dominant_handedness=dom_hand,
            handedness_source=hand_source,
            source_pipeline=self.source_pipeline,
            camera_id=self.camera_id,
            camera_width=self.camera_width,
            camera_height=self.camera_height,
            camera_fps=self.camera_fps,
            actual_sample_hz=actual_hz,
            input_mirrored=self.input_mirrored,
            coordinate_space=self.coordinate_space,
            landmark_third_dimension=("z" if self.source_pipeline == "mediapipe"
                                      else "score"),
            started_at=self._start_time,
            ended_at=time.monotonic(),
            frame_count=len(frames),
            valid_frame_count=qr.valid_frame_count,
            valid_frame_ratio=(qr.valid_frame_count / qr.total_frames) if qr.total_frames > 0 else 0.0,
            ambiguous_frame_count=qr.ambiguous_frame_count,
            ambiguous_frame_ratio=(qr.ambiguous_frame_count / qr.total_frames) if qr.total_frames > 0 else 0.0,
            dropped_frame_count=max(0, self._sample_attempts - len(frames)),
            file_path="",  # 由 writer 填写
            status=status,
            rejection_reason=reason,
            collector_version=COLLECTOR_VERSION,
        )

        return {
            "arrays": arrays,
            "metadata": metadata,
            "quality_result": qr,
        }
