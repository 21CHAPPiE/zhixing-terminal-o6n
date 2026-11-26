#!/usr/bin/env python3
"""
gesture_pipeline_mediapipe.py — MediaPipe 手势识别流水线（优化版）

优化项:
  1. 左右手修正: MediaPipe 假设镜像输入，USB 摄像头需要翻转 handedness
  2. 速度优化: 降分辨率(640x480) + lite模型(model_complexity=0) + 跳帧检测
  3. 静态手势: 默认使用几何 RBF-SVM；规则分类器作为回退并保留挥手时序

不创建显示窗口 — 通过回调输出结果。
"""

import sys
import os
import time
import logging
from collections import deque
from typing import Callable, Optional, List, Tuple, Dict

import numpy as np

try:
    import cv2
except ImportError:  # 允许纯追踪状态单测在无 OpenCV 的 PC 环境导入模块
    cv2 = None

logger = logging.getLogger(__name__)

# ── 手势分类器（与原 pipeline 共享）───────────────────────────────────────────────
from gesture_classifier import (
    classify_gesture_full,
    compute_gesture_match_scores,
    GestureStabilizer,
    CONTROL_ENABLE_GESTURE,
    CONTROL_DISABLE_GESTURE,
    HANDNESS_BY_NAME,
    normalize_primary_hand,
    reset_hand_smoother,
)
from gesture_heartbeat import GestureBroadcaster
from gesture_ws_payload import normalize_hand_landmarks
from gesture_dataset.learned_runtime import (
    LearnedGestureRuntime,
    learned_label_to_gesture,
    prediction_quality,
    resolve_learned_model_path,
)

# ── 配置 ────────────────────────────────────────────────────────────────────────────
CAM_W      = 1280
CAM_H      = 720

# ── MediaPipe 推理分辨率（降低分辨率大幅提升速度）──
MP_W       = 640
MP_H       = 480

# ── 跳帧: 每 N 帧做一次完整推理，中间帧用追踪结果 ──
DETECT_INTERVAL = 2   # 每 2 帧检测 1 次

# ── 屏幕边缘检测：手在画面边缘时跳过分类（landmark 不可靠） ──
EDGE_MARGIN = 0.12  # 画面宽/高的 12%
EDGE_HARD_MARGIN = 0.04

# ── 手面积阈值（过滤假正）──
MIN_HAND_AREA_PX = 8000   # 降低阈值以适配低分辨率
DEFAULT_HAND_LANDMARKER_MODEL = os.path.abspath(os.path.join(
    os.path.dirname(__file__), 'hand_git', 'model', 'hand_landmarker.task'))


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ('1', 'true', 'yes', 'on')


def resolve_mediapipe_handness(label: str, swap: bool) -> Optional[int]:
    """将 MediaPipe 标签转换为协议语义：0=用户左手，1=用户右手。"""
    raw = {'left': 0, 'right': 1}.get(str(label).strip().lower())
    if raw is None:
        return None
    return 1 - raw if swap else raw


def output_x_ratio(x: float, width: float, input_mirrored: bool,
                   user_facing: bool = True) -> float:
    """输出稳定的坐标语义；user_facing=True 时向右移动始终使 x 增大。"""
    ratio = float(np.clip(x / max(float(width), 1.0), 0.0, 1.0))
    return 1.0 - ratio if user_facing and not input_mirrored else ratio


class GestureConfidenceTracker:
    """把关键点质量与已接受手势的时序稳定度合成为手势置信度。"""
    def __init__(self):
        self._states = {}

    def reset(self, side=None):
        if side is None:
            self._states.clear()
        else:
            self._states.pop(side, None)

    def update(self, side: int, gesture: str, signal_quality: float,
               now: float) -> float:
        if not gesture or gesture == '无':
            self.reset(side)
            return 0.0
        state = self._states.get(side)
        if state is None or state['gesture'] != gesture:
            state = {'gesture': gesture, 'count': 1, 'since': now}
            self._states[side] = state
        else:
            state['count'] += 1
        held = max(0.0, now - state['since'])
        stability = min(1.0, 0.55 + 0.12 * (state['count'] - 1)
                        + 0.33 * min(1.0, held / 0.4))
        return float(np.clip(signal_quality, 0.0, 1.0) * (0.78 + 0.22 * stability))


class PresenceControlGuard:
    """无手先暂停，长时间离开才撤销控制，避免五秒停顿就被强制关闭。"""
    def __init__(self, suspend_after_s=2.0, disable_after_s=45.0):
        self.suspend_after_s = suspend_after_s
        self.disable_after_s = disable_after_s
        self.no_hand_since = None

    def update(self, hands_present: bool, enabled: bool, now: float):
        if not enabled:
            self.no_hand_since = None
            return False, False, 0.0
        if hands_present:
            self.no_hand_since = None
            return True, False, 0.0
        if self.no_hand_since is None:
            self.no_hand_since = now
        elapsed = max(0.0, now - self.no_hand_since)
        if elapsed >= self.disable_after_s:
            self.no_hand_since = None
            return False, False, elapsed
        return True, elapsed >= self.suspend_after_s, elapsed


class BimanualGestureGate:
    """双手动作的置信度、同步、空间与进入驻留门控。"""
    SPECS = {
        ('捏合', '捏合'): ('scale_drag', 0.18, 3, 0.12, 0.90, 0.55),
        ('握拳', '握拳'): ('exit_system', 1.20, 8, 0.18, 0.80, 0.35),
        ('握拳', '张开手掌'): ('voice_activate', 0.30, 4, 0.12, 0.75, 0.45),
        ('张开手掌', '握拳'): ('voice_activate', 0.30, 4, 0.12, 0.75, 0.45),
    }

    def __init__(self, min_confidence=0.70, max_sync_s=0.12):
        self.min_confidence = min_confidence
        self.max_sync_s = max_sync_s
        self._candidate = None
        self._since = 0.0
        self._frames = 0
        self._active_since = None

    def reset(self):
        self._candidate = None
        self._since = 0.0
        self._frames = 0
        self._active_since = None

    def update(self, left: dict, right: dict, now: float):
        spec = self.SPECS.get((left.get('gesture'), right.get('gesture')))
        reason = 'gesture_mismatch'
        if spec:
            name, dwell, min_frames, min_dist, max_dist, max_dy = spec
            confidence = min(float(left.get('confidence', 0.0)),
                             float(right.get('confidence', 0.0)))
            sync = abs(float(left.get('sample_time', now))
                       - float(right.get('sample_time', now)))
            sample_age = max(0.0, now - min(float(left.get('sample_time', now)),
                                             float(right.get('sample_time', now))))
            dx = float(left.get('x', 0.5)) - float(right.get('x', 0.5))
            dy = float(left.get('y', 0.5)) - float(right.get('y', 0.5))
            distance = float(np.hypot(dx, dy))
            if confidence < self.min_confidence:
                reason = 'low_confidence'
            elif sync > self.max_sync_s:
                reason = 'out_of_sync'
            elif sample_age > self.max_sync_s:
                reason = 'stale_sample'
            elif not (min_dist <= distance <= max_dist) or abs(dy) > max_dy:
                reason = 'spatial_gate'
            else:
                if self._candidate != name:
                    self._candidate, self._since, self._frames = name, now, 1
                    self._active_since = None
                else:
                    self._frames += 1
                held = max(0.0, now - self._since)
                if self._frames >= min_frames and held >= dwell:
                    if self._active_since is None:
                        self._active_since = now
                    return name, {'state': 'active', 'confidence': confidence,
                                  'held_s': round(held, 3), 'reason': 'accepted'}
                return 'none', {'state': 'holding', 'confidence': confidence,
                                'held_s': round(held, 3), 'reason': 'dwell'}
        self.reset()
        return 'none', {'state': 'idle', 'confidence': 0.0,
                        'held_s': 0.0, 'reason': reason}


class Hand:
    """手部追踪对象

    模拟 hand_git/handtracker.py 中的 HandTracker 接口
    """

    def __init__(self, handness: int):
        self.handness = handness  # 0=左手, 1=右手
        self.useful = False       # 是否有效
        self.lm = None            # (21, 3) 关键点 (x, y, z) — 原始分辨率坐标
        self.cx = 0               # 中心 x
        self.cy = 0               # 中心 y
        self.x1 = 0               # 边界框 x1
        self.y1 = 0               # 边界框 y1
        self.x2 = 0               # 边界框 x2
        self.y2 = 0               # 边界框 y2
        self.gesture = ''         # 英文手势名称
        self.xyz = (0, 0, 0)      # (cx, cy, 平均深度)
        self._handedness_score = 0.0  # 仅表示左右手标签可信度，不是手势置信度
        self.frame_width = CAM_W
        self.frame_height = CAM_H


class _ThreadedHands:
    """Preserve the Hands process/close API for an explicit XNNPACK graph."""

    def __init__(self, original, max_hands):
        from mediapipe.framework import calculator_pb2
        from mediapipe.calculators.tensor import inference_calculator_pb2
        from mediapipe.python.solution_base import SolutionBase
        graph = calculator_pb2.CalculatorGraphConfig()
        graph.ParseFromString(original._graph.binary_config)
        count = 0
        for node in graph.node:
            if node.calculator == 'InferenceCalculatorCpu':
                options = node.options.Extensions[
                    inference_calculator_pb2.InferenceCalculatorOptions.ext]
                options.delegate.xnnpack.num_threads = 4
                count += 1
        if count == 0:
            original.close()
            raise RuntimeError('No CPU inference nodes for the tuned MediaPipe profile')
        original.close()
        self._solution = SolutionBase(
            graph_config=graph,
            side_inputs={'model_complexity': 0, 'num_hands': max_hands,
                         'use_prev_landmarks': True},
            outputs=['multi_hand_landmarks', 'multi_hand_world_landmarks',
                     'multi_handedness'])

    def process(self, image):
        return self._solution.process(input_data={'image': image})

    def close(self):
        self._solution.close()

    def __getattr__(self, name):
        return getattr(self._solution, name)


class MediaPipeHandTracker:
    """基于 MediaPipe 的手部跟踪器（优化版）

    优化:
      - model_complexity=0 (lite 模型，速度更快)
      - 降低输入分辨率 (640x480)
      - 跳帧检测 (追踪帧跳过完整推理)
      - 左右手修正 (USB 摄像头非镜像)
    """

    def __init__(self, max_hands: int = 2, input_mirrored: bool = False,
                 swap_handedness: Optional[bool] = None):
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装，无法启动 MediaPipe 手势流水线")
        try:
            import mediapipe as mp
        except ImportError:
            raise RuntimeError("mediapipe 未安装，请运行: pip install mediapipe")

        # Process-local tuning; use MEDIAPIPE_CPU_PROFILE=legacy to roll back.
        self.cpu_thread_profile = os.getenv(
            'MEDIAPIPE_CPU_PROFILE', 'tuned').strip().lower()
        if self.cpu_thread_profile not in ('tuned', 'legacy'):
            raise ValueError('MEDIAPIPE_CPU_PROFILE must be tuned or legacy')

        self.input_mirrored = bool(input_mirrored)
        self.swap_handedness = (not self.input_mirrored
                                if swap_handedness is None else bool(swap_handedness))
        self._mp = mp
        self._tasks_mode = not hasattr(mp, 'solutions')
        self._last_timestamp_ms = 0
        if not self._tasks_mode:
            self.mp_hands = mp.solutions.hands
            self.hands = self.mp_hands.Hands(
                static_image_mode=False,       # 视频流模式，利用追踪
                max_num_hands=max_hands,
                model_complexity=0,            # ★ lite 模型，速度最快
                min_detection_confidence=0.6,  # 略降低以提高检出率
                min_tracking_confidence=0.5,
            )
            if self.cpu_thread_profile == 'tuned':
                self.hands = _ThreadedHands(self.hands, max_hands)
                cv2.setNumThreads(1)
            backend = 'legacy-solutions'
        else:
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision
            model_path = os.getenv(
                'MEDIAPIPE_HAND_LANDMARKER_MODEL', DEFAULT_HAND_LANDMARKER_MODEL)
            if not os.path.isfile(model_path):
                raise RuntimeError(
                    "MediaPipe Tasks 需要 hand_landmarker.task；请设置 "
                    "MEDIAPIPE_HAND_LANDMARKER_MODEL 或放置到 " +
                    DEFAULT_HAND_LANDMARKER_MODEL)
            options = vision.HandLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=model_path),
                running_mode=vision.RunningMode.VIDEO,
                num_hands=max_hands,
                min_hand_detection_confidence=0.6,
                min_hand_presence_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            self.hands = vision.HandLandmarker.create_from_options(options)
            backend = 'tasks-hand-landmarker'
            if self.cpu_thread_profile == 'tuned':
                logger.warning('Tuned CPU profile is validated only for legacy '
                               'MediaPipe solutions; Tasks keeps native defaults')


        # 追踪状态
        self.trackers: List[Hand] = [
            Hand(handness=0), Hand(handness=1)
        ]
        self.point_history: List[deque] = [
            deque([(-1, -1)] * 16, maxlen=16) for _ in range(max_hands)
        ]

        # 跳帧控制
        self._frame_idx = 0

        # 缓存上一次检测结果（用于跳帧时复用）
        self._last_detected: List[Hand] = []

        logger.info("[MediaPipe] Hand tracker 初始化成功 (%s, %dx%d)",
                    backend, MP_W, MP_H)

    def update(self, frame: np.ndarray) -> List[Hand]:
        """更新手部追踪

        Args:
            frame: 原始分辨率 BGR 帧 (CAM_W x CAM_H)

        Returns:
            List[Hand]，handness 0=左手, 1=右手 (已修正镜像)
        """
        self._frame_idx += 1
        orig_h, orig_w = frame.shape[:2]

        # ── 降分辨率推理 ──────────────────────────────────────────────
        # 缩放到 MP_W x MP_H 供 MediaPipe 推理
        small = cv2.resize(frame, (MP_W, MP_H), interpolation=cv2.INTER_LINEAR)
        frame_rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)

        # ── MediaPipe 推理 ────────────────────────────────────────────
        if self._tasks_mode:
            timestamp_ms = max(self._last_timestamp_ms + 1,
                               int(time.monotonic() * 1000))
            self._last_timestamp_ms = timestamp_ms
            mp_image = self._mp.Image(
                image_format=self._mp.ImageFormat.SRGB,
                data=np.ascontiguousarray(frame_rgb))
            results = self.hands.detect_for_video(mp_image, timestamp_ms)
            landmark_sets = results.hand_landmarks
            handedness_sets = results.handedness
        else:
            results = self.hands.process(frame_rgb)
            landmark_sets = results.multi_hand_landmarks or []
            handedness_sets = results.multi_handedness or []

        if not landmark_sets:
            # 无手时标记所有 tracker 为无效
            for t in self.trackers:
                t.useful = False
                t.lm = None
            self._last_detected = []
            return self.trackers

        # ── 坐标缩放比例 ──────────────────────────────────────────────
        scale_x = orig_w / MP_W
        scale_y = orig_h / MP_H

        detected_hands = []
        for i, hand_landmarks in enumerate(landmark_sets):
            # 提取 21 关键点 (x, y, z) — 转换到原始分辨率
            kpts = np.zeros((21, 3), dtype=np.float32)
            landmark_values = (hand_landmarks if self._tasks_mode
                               else hand_landmarks.landmark)
            for j, lm in enumerate(landmark_values):
                kpts[j, 0] = lm.x * MP_W * scale_x   # x (原始分辨率像素)
                kpts[j, 1] = lm.y * MP_H * scale_y   # y (原始分辨率像素)
                kpts[j, 2] = lm.z * scale_x           # z (相对深度，同比例缩放)

            # 计算边界框
            xs = kpts[:, 0]
            ys = kpts[:, 1]
            x1, y1 = max(0, xs.min() - 20), max(0, ys.min() - 20)
            x2, y2 = min(orig_w, xs.max() + 20), min(orig_h, ys.max() + 20)

            # 计算面积
            area = (x2 - x1) * (y2 - y1)
            if area < MIN_HAND_AREA_PX:
                continue

            cx = (x1 + x2) / 2
            cy = (y1 + y2) / 2

            # ── 左右手修正 ──────────────────────────────────────────────
            # MediaPipe 假设输入是镜像（自拍模式），handedness 标签:
            #   "Right" → 镜像中的右手 → 实际是用户的左手 (USB 摄像头非镜像)
            #   "Left"  → 镜像中的左手 → 实际是用户的右手
            # 因此需要翻转 handedness
            if self._tasks_mode:
                category = handedness_sets[i][0]
                raw_label = category.category_name
                raw_score = category.score
            else:
                category = handedness_sets[i].classification[0]
                raw_label = category.label
                raw_score = category.score
            handness = resolve_mediapipe_handness(raw_label, self.swap_handedness)
            if handness is None:
                continue

            # 创建手部对象
            hand = Hand(handness=handness)
            hand.lm = kpts
            hand.cx = int(cx)
            hand.cy = int(cy)
            hand.x1 = int(x1)
            hand.y1 = int(y1)
            hand.x2 = int(x2)
            hand.y2 = int(y2)
            hand.useful = True
            hand.gesture = ''
            hand._handedness_score = float(np.clip(raw_score, 0.0, 1.0))
            hand.frame_width = orig_w
            hand.frame_height = orig_h

            detected_hands.append(hand)

        # 更新追踪器
        self._update_trackers(detected_hands)
        self._last_detected = detected_hands

        return self.trackers

    def _update_trackers(self, detected_hands: List[Hand]):
        """将检测到的手更新到追踪器中（最近邻匹配）"""
        # 重置所有 tracker 状态
        for t in self.trackers:
            t.useful = False

        used_indices = set()

        for hand in detected_hands:
            best_idx = -1
            best_dist = float('inf')

            for i, tracker in enumerate(self.trackers):
                if i in used_indices:
                    continue

                # 优先匹配相同 handness
                if tracker.handness == hand.handness:
                    if tracker.cx > 0 and tracker.cy > 0:
                        dist = np.sqrt((tracker.cx - hand.cx)**2 +
                                       (tracker.cy - hand.cy)**2)
                        if dist < 300:  # 300像素内认为同一只手
                            if dist < best_dist:
                                best_dist = dist
                                best_idx = i
                    else:
                        best_idx = i
                        break

            # 如果没找到相同 handness，找空闲 tracker
            if best_idx < 0:
                for i, tracker in enumerate(self.trackers):
                    if i not in used_indices and not tracker.useful:
                        # 复用这个 tracker，更新 handness
                        tracker.handness = hand.handness
                        best_idx = i
                        break

            if best_idx >= 0:
                tracker = self.trackers[best_idx]
                tracker.lm = hand.lm
                tracker.cx = hand.cx
                tracker.cy = hand.cy
                tracker.x1 = hand.x1
                tracker.y1 = hand.y1
                tracker.x2 = hand.x2
                tracker.y2 = hand.y2
                tracker.useful = True
                tracker.gesture = hand.gesture
                tracker.handness = hand.handness
                tracker._handedness_score = hand._handedness_score
                tracker.frame_width = hand.frame_width
                tracker.frame_height = hand.frame_height
                used_indices.add(best_idx)

    def update_point_history(self):
        """更新指尖轨迹历史"""
        active_by_side = {
            tracker.handness: tracker
            for tracker in self.trackers
            if tracker.useful and tracker.handness in (0, 1)
        }
        for side in (0, 1):
            tracker = active_by_side.get(side)
            if tracker is not None and tracker.lm is not None and tracker.lm.size >= 21:
                self.point_history[side].append(
                    (int(tracker.lm[8, 0]), int(tracker.lm[8, 1])))
            else:
                self.point_history[side].append((-1, -1))


class GesturePipelineMediaPipe:
    """
    MediaPipe 手势识别流水线（优化版）

    用法:
        pipeline = GesturePipelineMediaPipe(camera_id=11)
        pipeline.set_frame_callback(my_display.on_frame)
        pipeline.set_gesture_callback(my_broadcast)
        pipeline.start()  # 阻塞，直到 stop()
    """

    def __init__(self, camera_id: int = 11, primary_hand: str = 'right',
                 mirror_camera: Optional[bool] = None,
                 output_user_space: Optional[bool] = None,
                 swap_handedness: Optional[bool] = None,
                 learned_model_path: Optional[str] = None,
                 use_learned_model: Optional[bool] = None):
        self.camera_id = camera_id
        self._primary_hand = normalize_primary_hand(primary_hand)
        self._mirror_camera = (_env_bool('GESTURE_CAMERA_MIRRORED', False)
                               if mirror_camera is None else bool(mirror_camera))
        self._output_user_space = (_env_bool('GESTURE_OUTPUT_USER_SPACE', True)
                                   if output_user_space is None else bool(output_user_space))
        self._swap_handedness = swap_handedness
        self._use_learned_model = (
            _env_bool(
                'GESTURE_USE_LEARNED',
                _env_bool('GESTURE_MEDIAPIPE_USE_LEARNED', True))
            if use_learned_model is None else bool(use_learned_model))
        self._learned_model_path = str(
            resolve_learned_model_path(learned_model_path))
        self._learned_runtime = None
        self._learned_fallback_logged = False

        # 回调
        self._on_frame: Optional[Callable] = None
        self._on_gesture: Optional[Callable] = None
        self._hand_observer: Optional[Callable] = None

        # MediaPipe 追踪器
        self._tracker: Optional[MediaPipeHandTracker] = None

        # 状态
        self._running = False
        self._gesture_active = True  # MediaPipe 不需要人体激活，始终激活

        # 计数
        self._frame_count = 0
        self._fps_time = time.time()
        self._fps_val = 0.0

        self._control_enabled = False
        self._prev_hand_gesture = {}
        self._stabilizer = GestureStabilizer()
        self._no_hand_since = None
        self._broadcaster: Optional[GestureBroadcaster] = None
        self._confidence = GestureConfidenceTracker()
        self._presence_guard = PresenceControlGuard()
        self._bimanual_gate = BimanualGestureGate()
        self._control_suspended = False
        self._load_learned_classifier()

    @property
    def classifier_backend(self) -> str:
        if self._learned_runtime is None:
            return 'rules'
        return self._learned_runtime.model_type

    @property
    def classifier_model_path(self) -> Optional[str]:
        return (self._learned_model_path
                if self._learned_runtime is not None else None)

    def _load_learned_classifier(self):
        if not self._use_learned_model:
            logger.info("MediaPipe 静态手势分类器: rules（已禁用学习模型）")
            return
        try:
            self._learned_runtime = LearnedGestureRuntime.load(
                self._learned_model_path, source_pipeline='mediapipe')
            logger.info(
                "MediaPipe 静态手势分类器: %s (%s)",
                self._learned_runtime.model_type,
                self._learned_model_path)
        except (OSError, ValueError, KeyError) as exc:
            self._learned_runtime = None
            logger.warning(
                "学习模型加载失败，MediaPipe 回退规则分类器: %s", exc)

    def _reset_learned_hand(self, handedness: int):
        if self._learned_runtime is not None:
            self._learned_runtime.reset(handedness)

    def _learned_static_candidate(self, hand: Hand):
        """Return (protocol gesture, prediction) from the learned static model."""
        if self._learned_runtime is None:
            return None, None
        result = self._learned_runtime.update(hand.handness, hand.lm)
        return result.gesture, result.prediction

    def set_frame_callback(self, cb: Callable):
        """设置帧回调: cb(frame_bgr, gesture_str, confidence)"""
        self._on_frame = cb

    def set_gesture_callback(self, cb: Callable):
        """设置手势回调: cb(gesture_str, x_ratio, y_ratio, is_active)"""
        self._on_gesture = cb

    def set_hand_observer(self, cb: Optional[Callable]):
        """注册只读关键点快照 observer；不改变分类和广播行为。"""
        self._hand_observer = cb

    def _emit_hand_observation(self, frame, trackers):
        if self._hand_observer is None or frame is None:
            return
        try:
            hands = []
            for hand in trackers or ():
                if not getattr(hand, 'useful', False):
                    continue
                landmarks = np.asarray(getattr(hand, 'lm', ()), dtype=np.float32)
                if landmarks.shape != (21, 3):
                    continue
                hands.append({
                    'landmarks': landmarks.copy(), 'scores': None,
                    'bbox': (hand.x1, hand.y1, hand.x2, hand.y2),
                    'wrist': tuple(float(v) for v in landmarks[0, :2]),
                    'cx': float(hand.cx), 'cy': float(hand.cy),
                    'detected_handedness': int(hand.handness),
                    'handedness_confidence': float(hand._handedness_score),
                    'handedness_source': 'model_handedness',
                })
            self._hand_observer({
                'hands': hands, 'frame_id': int(self._frame_count),
                'timestamp_monotonic': time.monotonic(),
                'camera_width': int(frame.shape[1]), 'camera_height': int(frame.shape[0]),
                'input_mirrored': bool(self._mirror_camera),
                'coordinate_space': ('mirrored_camera_pixels' if self._mirror_camera
                                     else 'camera_pixels'),
                'landmark_third_dimension': 'z', 'source_pipeline': 'mediapipe',
            })
        except Exception as exc:
            logger.debug("关键点 observer 异常: %s", exc)

    def set_primary_hand(self, primary_hand: str):
        self._primary_hand = normalize_primary_hand(primary_hand)

    def _classify_hand(self, hand: Hand):
        """分类单只手的手势"""
        now = time.time()
        frame_w = max(float(getattr(hand, 'frame_width', CAM_W)), 1.0)
        frame_h = max(float(getattr(hand, 'frame_height', CAM_H)), 1.0)
        cur_x = hand.cx / frame_w
        cur_y = hand.cy / frame_h
        prev = self._prev_hand_gesture.get(hand.handness)
        prev_gesture = prev[0] if prev else '无'
        prev_x = prev[1] if prev else cur_x
        prev_y = prev[2] if prev else cur_y
        prev_ts = prev[3] if prev else now - 999

        # 手刚出现时 landmark 可能还未填充
        if hand.lm is None or hand.lm.size < 42:
            self._stabilizer.reset(hand.handness)
            reset_hand_smoother(hand.handness)
            self._prev_hand_gesture.pop(hand.handness, None)
            self._confidence.reset(hand.handness)
            self._reset_learned_hand(hand.handness)
            return '无', False, 0.0

        # 边缘采用硬拒绝 + 软降级，避免正常靠边操作突然完全失效。
        edge_factor = 1.0
        if hand.lm is not None and hand.lm.size >= 42:
            min_x = np.min(hand.lm[:, 0])
            max_x = np.max(hand.lm[:, 0])
            min_y = np.min(hand.lm[:, 1])
            max_y = np.max(hand.lm[:, 1])
            margins = [min_x / frame_w, 1.0 - max_x / frame_w,
                       min_y / frame_h, 1.0 - max_y / frame_h]
            min_margin = min(margins)
            if min_margin < EDGE_HARD_MARGIN:
                self._stabilizer.reset(hand.handness)
                reset_hand_smoother(hand.handness)
                self._prev_hand_gesture.pop(hand.handness, None)
                self._confidence.reset(hand.handness)
                self._reset_learned_hand(hand.handness)
                return '无', False, 0.0
            if min_margin < EDGE_MARGIN:
                edge_factor = 0.5 + 0.5 * ((min_margin - EDGE_HARD_MARGIN)
                                           / (EDGE_MARGIN - EDGE_HARD_MARGIN))

        # 计算额外特征
        trajectory_dx = 0.0
        if self._tracker is not None:
            pts = self._tracker.point_history[hand.handness]
            valid = [(x, y) for x, y in pts if x >= 0]
            if len(valid) >= 2:
                trajectory_dx = sum(
                    np.linalg.norm((valid[i+1][0] - valid[i][0],
                                    valid[i+1][1] - valid[i][1]))
                    for i in range(len(valid)-1)
                ) / CAM_W

        # 提取 z 坐标（MediaPipe 提供相对深度）
        hand_z = float(np.mean(hand.lm[:, 2])) if hand.lm is not None else 0

        # 调用 classify_gesture_full 进行分类
        rule_candidate, rule_is_system = classify_gesture_full(
            hand.lm, prev_gesture, prev_ts, prev_x, prev_y, cur_x, cur_y, now,
            trajectory_dx=trajectory_dx,
            scores=None,  # MediaPipe 不输出关键点置信度
            rotation=-4,
            hand_z=hand_z,
            trajectory_dir='Unknown',
            handness=hand.handness,
            edge_factor=edge_factor,
        )

        learned_prediction = None
        if self._learned_runtime is not None:
            try:
                candidate_gesture, learned_prediction = \
                    self._learned_static_candidate(hand)
                # Static open-palm classification remains the prerequisite for
                # the existing trajectory-based wave detector.
                if (rule_candidate == '挥手' and
                        candidate_gesture == '张开手掌'):
                    candidate_gesture = '挥手'
                is_system = candidate_gesture in (
                    CONTROL_ENABLE_GESTURE, CONTROL_DISABLE_GESTURE)
                self._learned_fallback_logged = False
            except (ValueError, KeyError, TypeError) as exc:
                candidate_gesture, is_system = rule_candidate, rule_is_system
                if not self._learned_fallback_logged:
                    logger.warning("学习模型单帧推理失败，回退规则分类: %s", exc)
                    self._learned_fallback_logged = True
        else:
            candidate_gesture, is_system = rule_candidate, rule_is_system

        match_name = '张开手掌' if candidate_gesture == '挥手' else candidate_gesture
        match_scores = compute_gesture_match_scores(hand.lm)
        geometry_quality = float(match_scores.get(match_name, 0.0))
        if learned_prediction is not None and candidate_gesture != '无':
            geometry_quality = prediction_quality(
                learned_prediction, self._learned_runtime.model_type)

        if (learned_prediction is not None and
                candidate_gesture not in (
                    '挥手', CONTROL_ENABLE_GESTURE,
                    CONTROL_DISABLE_GESTURE)):
            # LearnedGestureRuntime already applies its responsive two-frame
            # gate. Avoid a second generic two-frame wait for normal actions.
            self._stabilizer.reset(hand.handness)
            gesture_cn = candidate_gesture
        else:
            gesture_cn = self._stabilizer.update(
                hand.handness, candidate_gesture, now)
        is_system = bool(is_system and gesture_cn == candidate_gesture)

        self._prev_hand_gesture[hand.handness] = (gesture_cn, cur_x, cur_y, now)
        area = max(0.0, float((hand.x2 - hand.x1) * (hand.y2 - hand.y1)))
        size_quality = float(np.clip((area / MIN_HAND_AREA_PX - 1.0) / 3.0, 0.0, 1.0))
        detection_quality = 0.82 + 0.18 * size_quality
        signal_quality = edge_factor * (
            0.65 * detection_quality + 0.35 * geometry_quality)
        gesture_confidence = self._confidence.update(
            hand.handness, gesture_cn, signal_quality, now)
        return gesture_cn, is_system, gesture_confidence

    def start(self):
        """启动手势识别循环（阻塞）"""
        logger.info("加载 MediaPipe 手势识别模型 (lite, 640x480)...")
        logger.info("正式静态手势分类后端: %s", self.classifier_backend)

        # 加载 MediaPipe 追踪器
        self._tracker = MediaPipeHandTracker(
            max_hands=2,
            input_mirrored=self._mirror_camera,
            swap_handedness=self._swap_handedness,
        )

        # 打开摄像头
        cap = cv2.VideoCapture(self.camera_id)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc('M', 'J', 'P', 'G'))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAM_W)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAM_H)
        if not cap.isOpened():
            logger.error(f"无法打开摄像头 {self.camera_id}")
            return

        logger.info(f"摄像头 {self.camera_id} 已打开 ({CAM_W}x{CAM_H})")

        # 初始化广播器
        self._broadcaster = GestureBroadcaster(
            send_fn=lambda topic, p: self._on_gesture(p) if self._on_gesture else None,
            heartbeat_s=0.05,
        )

        self._running = True
        logger.info("✅ MediaPipe 手势识别流水线启动完成")

        frame_pre = None

        while self._running and cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break

            self._frame_count += 1

            # ── 更新手部追踪 ────────────────────────────────────────────────
            working_frame = cv2.flip(frame, 1) if self._mirror_camera else frame
            trackers = self._tracker.update(working_frame)
            self._tracker.update_point_history()
            self._emit_hand_observation(working_frame, trackers)

            # ── 分类手势 ────────────────────────────────────────────────────
            right_gesture = '无'; right_x = 0.5; right_y = 0.5
            left_gesture = '无';  left_x = 0.5;  left_y = 0.5
            right_active = False; left_active = False
            right_system = False; left_system = False
            right_conf = 0.0; left_conf = 0.0
            right_hand_conf = 0.0; left_hand_conf = 0.0
            right_landmarks = []; left_landmarks = []
            seen_sides = set()

            for hand in trackers:
                if not hand.useful:
                    continue

                g, sys_flag, confidence = self._classify_hand(hand)
                seen_sides.add(hand.handness)
                x_ratio = output_x_ratio(
                    hand.cx, hand.frame_width, self._mirror_camera,
                    self._output_user_space)
                y_ratio = float(np.clip(hand.cy / max(hand.frame_height, 1), 0.0, 1.0))
                if hand.handness == 1:
                    right_gesture, right_x, right_y = g, x_ratio, y_ratio
                    right_active = g != '无'
                    right_system = sys_flag and confidence >= 0.72
                    right_conf = confidence
                    right_hand_conf = hand._handedness_score
                    right_landmarks = normalize_hand_landmarks(
                        hand.lm, hand.frame_width, hand.frame_height,
                        mirror_x=self._output_user_space and not self._mirror_camera)
                elif hand.handness == 0:
                    left_gesture, left_x, left_y = g, x_ratio, y_ratio
                    left_active = g != '无'
                    left_system = sys_flag and confidence >= 0.72
                    left_conf = confidence
                    left_hand_conf = hand._handedness_score
                    left_landmarks = normalize_hand_landmarks(
                        hand.lm, hand.frame_width, hand.frame_height,
                        mirror_x=self._output_user_space and not self._mirror_camera)

            for side in (0, 1):
                if side not in seen_sides:
                    self._stabilizer.reset(side)
                    reset_hand_smoother(side)
                    self._prev_hand_gesture.pop(side, None)
                    self._confidence.reset(side)
                    self._reset_learned_hand(side)

            primary_side = HANDNESS_BY_NAME[self._primary_hand]
            if primary_side == 1:
                primary_gesture, primary_active = right_gesture, right_active
                primary_system = right_system
                best_gesture, best_x, best_y, best_conf = (
                    right_gesture, right_x, right_y, right_conf)
                if not right_active and left_active:
                    best_gesture, best_x, best_y, best_conf = (
                        left_gesture, left_x, left_y, left_conf)
            else:
                primary_gesture, primary_active = left_gesture, left_active
                primary_system = left_system
                best_gesture, best_x, best_y, best_conf = (
                    left_gesture, left_x, left_y, left_conf)
                if not left_active and right_active:
                    best_gesture, best_x, best_y, best_conf = (
                        right_gesture, right_x, right_y, right_conf)

            # ── 系统门控 ────────────────────────────────────────────────────
            if (primary_system and primary_gesture == CONTROL_ENABLE_GESTURE
                    and not self._control_enabled):
                self._control_enabled = True
            elif (primary_system and primary_gesture == CONTROL_DISABLE_GESTURE
                    and self._control_enabled):
                self._control_enabled = False

            now_ts = time.time()
            self._control_enabled, self._control_suspended, no_hand_s = \
                self._presence_guard.update(bool(seen_sides), self._control_enabled, now_ts)

            left_sample = {'gesture': left_gesture, 'x': left_x, 'y': left_y,
                           'confidence': left_conf, 'sample_time': now_ts}
            right_sample = {'gesture': right_gesture, 'x': right_x, 'y': right_y,
                            'confidence': right_conf, 'sample_time': now_ts}
            if self._control_enabled and not self._control_suspended:
                combined_gesture, combined_meta = self._bimanual_gate.update(
                    left_sample, right_sample, now_ts)
            else:
                self._bimanual_gate.reset()
                combined_gesture, combined_meta = 'none', {
                    'state': 'idle', 'confidence': 0.0,
                    'held_s': 0.0, 'reason': 'control_inactive'}

            # ── WS 广播 (双手 payload，经 Broadcaster 去抖) ─────
            payload = {
                'right': {'gesture': right_gesture, 'x': round(right_x,4), 'y': round(right_y,4), 'is_active': right_active, 'confidence': round(right_conf, 3), 'confidence_source': 'geometry_temporal', 'handedness_confidence': round(right_hand_conf, 3), 'landmarks': right_landmarks, 'sample_time': now_ts},
                'left':  {'gesture': left_gesture,  'x': round(left_x,4),  'y': round(left_y,4),  'is_active': left_active, 'confidence': round(left_conf, 3), 'confidence_source': 'geometry_temporal', 'handedness_confidence': round(left_hand_conf, 3), 'landmarks': left_landmarks, 'sample_time': now_ts},
                'primary_hand': self._primary_hand,
                'combined': combined_gesture,
                'combined_meta': combined_meta,
                'control_enabled': self._control_enabled,
                'control_suspended': self._control_suspended,
                'control_state': ('suspended' if self._control_suspended else
                                  'enabled' if self._control_enabled else 'disabled'),
                'no_hand_s': round(no_hand_s, 2),
                'coordinate_space': ('user_mirror' if self._output_user_space else 'camera'),
            }
            if self._broadcaster and self._broadcaster.should_emit(payload, now_ts):
                self._broadcaster.emit('device/rock5a/gesture', payload, now_ts)

            # ── FPS ───────────────────────────────────────────────────────
            if self._frame_count % 30 == 0:
                now = time.time()
                elapsed = now - self._fps_time
                self._fps_val = 30 / elapsed if elapsed > 0 else 0
                self._fps_time = now
                logger.info(
                    f"[MediaPipe FPS {self._fps_val:.1f}] "
                    f"帧#{self._frame_count} "
                    f"L:{left_gesture} R:{right_gesture}"
                )

            # ── 帧回调 (OSD) ───────────────────────────────────────────
            self._emit_frame(frame_pre, best_gesture, best_conf,
                            left_gesture, right_gesture, self._control_enabled,
                            combined_gesture=combined_gesture)

            frame_pre = working_frame

        cap.release()
        self._release_models()
        logger.info("MediaPipe 手势识别流水线已停止")

    def stop(self):
        """停止手势识别"""
        self._running = False

    def _combine_gestures(self, left_g: str, right_g: str) -> str:
        """根据左右手独立手势推断双手联动动作。"""
        if left_g == '捏合' and right_g == '捏合':
            return 'scale_drag'
        if left_g == '握拳' and right_g == '握拳':
            return 'exit_system'
        if (left_g == '握拳' and right_g == '张开手掌') or \
           (left_g == '张开手掌' and right_g == '握拳'):
            return 'voice_activate'
        return 'none'

    def _emit_frame(self, frame, gesture_str, confidence, left_gesture='无',
                     right_gesture='无', control_enabled=False, combined_gesture='none'):
        """发射帧到显示回调"""
        if self._on_frame and frame is not None:
            try:
                self._on_frame(frame, gesture_str, confidence,
                              left_gesture=left_gesture,
                              right_gesture=right_gesture,
                              control_enabled=control_enabled,
                              combined_gesture=combined_gesture)
            except Exception as e:
                logger.debug(f"帧回调异常: {e}")

    def _release_models(self):
        """释放模型资源"""
        if self._tracker:
            try:
                self._tracker.hands.close()
            except Exception:
                pass
        self._tracker = None
