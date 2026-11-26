#!/usr/bin/env python3
"""
Tests for src/gesture_classifier.py — pure numpy module, no RKNN dependency.

Uses rotation-invariant finger detection combining:
  1. Distance ratio (curl_r = |tip-wrist| / |mcp-wrist|) — primary
  2. PIP joint angle — secondary
  3. Extension ratio — supplementary

Fixtures use non-collinear joints for curled fingers (anatomically correct).
"""

import unittest
import sys
import os
import math
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from gesture_classifier import (
    CONTROL_DISABLE_GESTURE,
    CONTROL_ENABLE_GESTURE,
    GestureStabilizer,
    classify_gesture_full,
    compute_gesture_match_scores,
    compute_finger_states,
    get_smoother,
    normalize_primary_hand,
    reset_all_smoothers,
    reset_hand_smoother,
)



_SCALE = 100  # scale factor to put coordinates in pixel range (> 10 for quality check)

def _make_lm(xy_pairs):
    """xy_pairs: list of (x, y) for each of 21 landmarks. Returns 21x3 array."""
    arr = np.ones((21, 3), dtype=np.float32)
    for i, (x, y) in enumerate(xy_pairs):
        arr[i, 0] = x * _SCALE
        arr[i, 1] = y * _SCALE
    return arr


def _make_fm(xy_pairs):
    """xy_pairs: list of (x, y) for each of 21 landmarks. Returns 21x2."""
    arr = np.zeros((21, 2), dtype=np.float32)
    for i, (x, y) in enumerate(xy_pairs):
        arr[i, 0] = x * _SCALE
        arr[i, 1] = y * _SCALE
    return arr


# ── Reusable finger segment patterns ──────────────────────────────────────────
# Each pattern takes the MCP x-position and returns (MCP, PIP, DIP, TIP) tuples.

def _straight_fm(x):
    """Extended finger in formulated space (joints collinear, pointing up)."""
    return [(x, -0.30), (x, -0.42), (x, -0.52), (x, -0.62)]


def _curled_fm(x):
    """Curled finger in formulated space (PIP offset creates angle < 90°).
    Finger curls toward wrist: PIP moves right, DIP folds back, TIP near wrist.
    """
    return [(x, -0.30), (x + 0.10, -0.20), (x - 0.02, -0.12), (x + 0.04, -0.08)]


def _straight_raw(x):
    """Extended finger in raw image space (pointing up = decreasing y)."""
    return [(x, 0.60), (x, 0.48), (x, 0.36), (x, 0.28)]


def _curled_raw(x):
    """Curled finger in raw image space (PIP offset creates angle < 90°)."""
    return [(x, 0.60), (x + 0.08, 0.66), (x - 0.02, 0.72), (x + 0.02, 0.76)]


# ── Formulated-space fixtures (wrist at origin, knuckles at y=-0.30) ──────────

def _fm_open():
    pts = [(0.00, 0.00)]  # wrist
    pts += [(0.05, -0.20), (0.10, -0.25), (0.15, -0.28), (0.20, -0.30)]  # thumb
    pts += _straight_fm(-0.08)  # index
    pts += _straight_fm(0.00)   # middle
    pts += _straight_fm(0.08)   # ring
    pts += _straight_fm(0.16)   # little
    return _make_fm(pts)


def _fm_fist():
    pts = [(0.00, 0.00)]  # wrist
    pts += [(0.05, -0.20), (0.10, -0.25), (0.15, -0.28), (0.20, -0.30)]  # thumb
    pts += _curled_fm(-0.08)  # index
    pts += _curled_fm(0.00)   # middle
    pts += _curled_fm(0.08)   # ring
    pts += _curled_fm(0.16)   # little
    return _make_fm(pts)


def _fm_only_index_open():
    pts = [(0.00, 0.00)]  # wrist
    pts += [(0.05, -0.20), (0.10, -0.25), (0.15, -0.28), (0.20, -0.30)]  # thumb
    pts += _straight_fm(-0.08)  # index open
    pts += _curled_fm(0.00)      # middle curled
    pts += _curled_fm(0.08)      # ring curled
    pts += _curled_fm(0.16)      # little curled
    return _make_fm(pts)


def _fm_victory():
    pts = [(0.00, 0.00)]  # wrist
    pts += [(0.05, -0.20), (0.10, -0.25), (0.15, -0.28), (0.20, -0.30)]  # thumb
    pts += _straight_fm(-0.08)  # index open
    pts += _straight_fm(0.00)   # middle open
    pts += _curled_fm(0.08)     # ring curled
    pts += _curled_fm(0.16)     # little curled
    return _make_fm(pts)


# ── Raw-space fixtures (wrist at (0.50, 0.80), knuckles at y=0.60) ────────────

def _raw_open():
    pts = [(0.50, 0.80)]  # wrist
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]  # thumb
    pts += _straight_raw(0.42)  # index
    pts += _straight_raw(0.48)  # middle
    pts += _straight_raw(0.54)  # ring
    pts += _straight_raw(0.60)  # little
    return _make_lm(pts)


def _raw_fist():
    pts = [(0.50, 0.80)]  # wrist
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]  # thumb
    pts += _curled_raw(0.42)  # index
    pts += _curled_raw(0.48)  # middle
    pts += _curled_raw(0.54)  # ring
    pts += _curled_raw(0.60)  # little
    return _make_lm(pts)


def _raw_pinch():
    """Pinch: thumb+index tips close, index tightly curled, others extended."""
    pts = [(0.50, 0.80)]  # wrist
    pts += [(0.45, 0.75), (0.40, 0.73), (0.38, 0.74), (0.42, 0.77)]  # thumb tip
    # Index: tightly curled to reach thumb — PIP offset, tip near wrist
    pts += [(0.42, 0.60), (0.48, 0.66), (0.40, 0.72), (0.42, 0.77)]  # index tip = thumb tip
    pts += _straight_raw(0.48)  # middle
    pts += _straight_raw(0.54)  # ring
    pts += _straight_raw(0.60)  # little
    return _make_lm(pts)


def _raw_ok():
    """OK: thumb+index form circle, index partially curled, others extended."""
    pts = [(0.50, 0.80)]  # wrist
    # Thumb reaches up to meet index tip
    pts += [(0.45, 0.75), (0.42, 0.70), (0.41, 0.67), (0.42, 0.64)]  # thumb tip
    # Index: partially curled, tip further from wrist (forming circle)
    pts += [(0.44, 0.54), (0.40, 0.58), (0.42, 0.62), (0.42, 0.64)]  # index tip = thumb tip
    pts += _straight_raw(0.48)  # middle
    pts += _straight_raw(0.54)  # ring
    pts += _straight_raw(0.60)  # little
    return _make_lm(pts)


def _raw_thumb_up():
    """Thumbs up: thumb pointing up, other fingers curled."""
    pts = [(0.50, 0.80)]  # wrist
    pts += [(0.50, 0.70), (0.50, 0.55), (0.50, 0.40), (0.50, 0.30)]  # thumb up
    pts += _curled_raw(0.42)  # index
    pts += _curled_raw(0.48)  # middle
    pts += _curled_raw(0.54)  # ring
    pts += _curled_raw(0.60)  # little
    return _make_lm(pts)


def _raw_victory():
    """Victory: index+middle extended, ring+little curled."""
    pts = [(0.50, 0.80)]
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]  # thumb
    pts += _straight_raw(0.42)  # index open
    pts += _straight_raw(0.48)  # middle open
    pts += _curled_raw(0.54)    # ring curled
    pts += _curled_raw(0.60)    # little curled
    return _make_lm(pts)


def _raw_index_curl():
    """Index curled, middle open, ring+little curled → 食指弯曲."""
    pts = [(0.50, 0.80)]
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]  # thumb
    pts += _curled_raw(0.42)    # index curled
    pts += _straight_raw(0.48)  # middle open
    pts += _curled_raw(0.54)    # ring curled
    pts += _curled_raw(0.60)    # little curled
    return _make_lm(pts)


def _raw_three_fingers():
    """三指伸展不在协议内，应安全降级。"""
    pts = [(0.50, 0.80)]
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]
    pts += _straight_raw(0.42)
    pts += _straight_raw(0.48)
    pts += _straight_raw(0.54)
    pts += _curled_raw(0.60)
    return _make_lm(pts)


def _raw_rock_pose():
    """食指+小指伸展，不应被宽松“中指+无名指弯曲”误判为握拳。"""
    pts = [(0.50, 0.80)]
    pts += [(0.45, 0.75), (0.40, 0.73), (0.35, 0.72), (0.30, 0.77)]
    pts += _straight_raw(0.42)
    pts += _curled_raw(0.48)
    pts += _curled_raw(0.54)
    pts += _straight_raw(0.60)
    return _make_lm(pts)


def _raw_partial_thumb_up():
    """拇指向上但无名指/小指仍张开，不是明确的开启命令。"""
    pts = [(0.50, 0.80)]
    pts += [(0.50, 0.70), (0.50, 0.55), (0.50, 0.40), (0.50, 0.30)]
    pts += _curled_raw(0.42)
    pts += _curled_raw(0.48)
    pts += _straight_raw(0.54)
    pts += _straight_raw(0.60)
    return _make_lm(pts)


def _rotate_landmarks(lm, angle_deg, cx, cy):
    """Rotate landmarks by angle_deg around center (cx, cy)."""
    angle_rad = math.radians(angle_deg)
    cos_a, sin_a = math.cos(angle_rad), math.sin(angle_rad)
    rotated = lm.copy()
    for i in range(len(lm)):
        dx = rotated[i, 0] - cx
        dy = rotated[i, 1] - cy
        rotated[i, 0] = cx + dx * cos_a - dy * sin_a
        rotated[i, 1] = cy + dx * sin_a + dy * cos_a
    return rotated


# ──────────────────────────────────────────────────────────────────────────────
#  Tests
# ──────────────────────────────────────────────────────────────────────────────

class TestComputeFingerStates(unittest.TestCase):

    def test_all_open(self):
        states = compute_finger_states(_fm_open())
        self.assertEqual(states["index"], 1)
        self.assertEqual(states["middle"], 1)
        self.assertEqual(states["ring"], 1)
        self.assertEqual(states["little"], 1)

    def test_all_closed(self):
        states = compute_finger_states(_fm_fist())
        self.assertEqual(states["index"], 0)
        self.assertEqual(states["middle"], 0)
        self.assertEqual(states["ring"], 0)
        self.assertEqual(states["little"], 0)

    def test_only_index(self):
        states = compute_finger_states(_fm_only_index_open())
        self.assertEqual(states["index"], 1)
        self.assertEqual(states["middle"], 0)
        self.assertEqual(states["ring"], 0)
        self.assertEqual(states["little"], 0)

    def test_two(self):
        states = compute_finger_states(_fm_victory())
        self.assertEqual(states["index"], 1)
        self.assertEqual(states["middle"], 1)
        self.assertEqual(states["ring"], 0)
        self.assertEqual(states["little"], 0)


class TestClassifyGestureFull(unittest.TestCase):

    def setUp(self):
        # 每个测试前重置 smoother 状态，避免时序滤波跨测试干扰
        reset_all_smoothers()

    def test_open_palm(self):
        lm = _raw_open()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "张开手掌")
        self.assertFalse(is_sys)

    def test_fist(self):
        lm = _raw_fist()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "握拳")
        self.assertFalse(is_sys)

    def test_pinch(self):
        lm = _raw_pinch()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "捏合")
        self.assertFalse(is_sys)

    def test_ok(self):
        lm = _raw_ok()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "OK")
        self.assertFalse(is_sys)

    def test_thumb_up(self):
        lm = _raw_thumb_up()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "大拇指朝上")
        self.assertTrue(is_sys)

    def test_victory(self):
        lm = _raw_victory()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "胜利")
        self.assertTrue(is_sys)  # 胜利现在是系统手势(关闭手势识别)

    def test_index_curl(self):
        lm = _raw_index_curl()
        gesture, is_sys = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, "食指弯曲")
        self.assertFalse(is_sys)

    def test_wave(self):
        """挥手: 张开手掌 + x 位置振荡4次方向反转 → 触发。"""
        lm = _raw_open()
        # 模拟左右摆动: x 从 0.3→0.6→0.3→0.6→0.3 (2.5次振荡 = 5次反转)
        xs = ([0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60,  # 右移
               0.55, 0.50, 0.45, 0.40, 0.35, 0.30,          # 左移
               0.35, 0.40, 0.45, 0.50, 0.55, 0.60,          # 右移
               0.55, 0.50, 0.45, 0.40, 0.35, 0.30,          # 左移
               0.35, 0.40, 0.45, 0.50, 0.55, 0.60])         # 右移
        found_wave = False
        for i, x in enumerate(xs):
            ts = i * 0.033  # ~30fps
            g, _ = classify_gesture_full(
                lm, None, ts, x, 0.5, x, 0.5, ts)
            if g == '挥手':
                found_wave = True
                break
        self.assertTrue(found_wave, '挥手振荡应被检测到')

    def test_wave_no_movement_no_wave(self):
        """无振荡 → 不触发挥手，返回张开手掌。"""
        lm = _raw_open()
        # 手不动，连续多帧同一位置
        for i in range(30):
            ts = i * 0.033
            g, _ = classify_gesture_full(
                lm, None, ts, 0.5, 0.5, 0.5, 0.5, ts)
            self.assertNotEqual(g, '挥手',
                f'帧{i}: 无振荡不应触发挥手')
        # 最后一帧应该是张开手掌
        self.assertEqual(g, '张开手掌')

    def test_is_system_gestures(self):
        thumb_lm = _raw_thumb_up()
        _, is_thumb = classify_gesture_full(
            thumb_lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertTrue(is_thumb)

        # 胜利现在也是系统手势 (关闭手势识别)
        victory_lm = _raw_victory()
        _, is_victory = classify_gesture_full(
            victory_lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertTrue(is_victory)

        # 挥手不再是系统手势 (需多帧振荡, 单帧不触发)
        wave_lm = _raw_open()
        _, is_wave = classify_gesture_full(
            wave_lm, None, 0.0, 0.0, 0.0, 0.5, 0.5, 0.0)
        self.assertFalse(is_wave)

        open_lm = _raw_open()
        _, is_open = classify_gesture_full(
            open_lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertFalse(is_open)

        fist_lm = _raw_fist()
        _, is_fist = classify_gesture_full(
            fist_lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertFalse(is_fist)

    def test_reject_hand_w_too_small(self):
        landmarks = np.ones((21, 3), dtype=np.float32)
        for i in range(21):
            landmarks[i, 0] = 4.0 + i * 0.05
            landmarks[i, 1] = 120.0
        gesture, is_sys = classify_gesture_full(
            landmarks, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
        self.assertEqual(gesture, '无')
        self.assertFalse(is_sys)

    def test_low_confidence_rejects_dangerous_system_gesture(self):
        """Missing ring/little evidence must not degrade an open hand to victory."""
        lm = _raw_open()  # all fingers extended
        scores = np.ones(21, dtype=np.float32) * 0.9
        scores[13:21] = 0.1  # ring and little keypoints low confidence
        gesture, is_system = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0, scores=scores)
        self.assertEqual(gesture, "无")
        self.assertFalse(is_system)

    def test_unknown_three_finger_pose_returns_none(self):
        gesture, is_system = classify_gesture_full(
            _raw_three_fingers(), None, None,
            0.0, 0.0, 0.5, 0.5, 0.0)
        self.assertEqual(gesture, '无')
        self.assertFalse(is_system)

    def test_rock_pose_is_not_degraded_to_fist_or_open_palm(self):
        gesture, is_system = classify_gesture_full(
            _raw_rock_pose(), None, None,
            0.0, 0.0, 0.5, 0.5, 0.0)
        self.assertEqual(gesture, '无')
        self.assertFalse(is_system)

    def test_thumb_enable_requires_all_non_thumb_fingers_curled(self):
        gesture, is_system = classify_gesture_full(
            _raw_partial_thumb_up(), None, None,
            0.0, 0.0, 0.5, 0.5, 0.0)
        self.assertNotEqual(gesture, CONTROL_ENABLE_GESTURE)
        self.assertFalse(is_system)

    def test_coordinate_scale_does_not_change_open_palm_match(self):
        for scale in (0.01, 20.0):
            reset_all_smoothers()
            landmarks = _raw_open().copy()
            landmarks[:, :2] *= scale
            gesture, is_system = classify_gesture_full(
                landmarks, None, None, 0.0, 0.0, 0.5, 0.5, 0.0)
            self.assertEqual(gesture, '张开手掌')
            self.assertFalse(is_system)

    def test_match_scores_are_gesture_specific_and_confidence_weighted(self):
        open_scores = compute_gesture_match_scores(_raw_open())
        fist_scores = compute_gesture_match_scores(_raw_fist())
        self.assertGreater(open_scores['张开手掌'], open_scores['握拳'])
        self.assertGreater(fist_scores['握拳'], fist_scores['张开手掌'])
        self.assertTrue(all(0.0 <= value <= 1.0 for value in open_scores.values()))

        landmark_scores = np.ones(21, dtype=np.float32) * 0.5
        weighted = compute_gesture_match_scores(_raw_open(), landmark_scores)
        self.assertLess(weighted['张开手掌'], open_scores['张开手掌'])

    def test_medium_confidence_cannot_emit_system_gesture(self):
        lm = _raw_victory()
        scores = np.ones(21, dtype=np.float32) * 0.30
        gesture, is_system = classify_gesture_full(
            lm, None, None, 0.0, 0.0, 0.0, 0.0, 0.0, scores=scores)
        self.assertEqual(gesture, "无")
        self.assertFalse(is_system)

    # ── 旋转不变性测试 ──────────────────────────────────────────

    def test_rotation_invariance_open_palm(self):
        """Open palm should be recognized at multiple rotation angles."""
        base = _raw_open()
        cx, cy = 0.5 * _SCALE, 0.8 * _SCALE
        for angle_deg in [0, 30, 60, 90, -30, -60, -90, 120, 180]:
            rotated = _rotate_landmarks(base, angle_deg, cx, cy)
            gesture, _ = classify_gesture_full(
                rotated, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
            self.assertEqual(gesture, "张开手掌",
                             f"Open palm failed at {angle_deg}°: got {gesture}")

    def test_rotation_invariance_fist(self):
        """Fist should be recognized at multiple rotation angles."""
        base = _raw_fist()
        cx, cy = 0.5 * _SCALE, 0.8 * _SCALE
        for angle_deg in [0, 30, 60, 90, -30, -60, -90, 120, 180]:
            rotated = _rotate_landmarks(base, angle_deg, cx, cy)
            gesture, _ = classify_gesture_full(
                rotated, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
            self.assertEqual(gesture, "握拳",
                             f"Fist failed at {angle_deg}°: got {gesture}")

    def test_rotation_invariance_victory(self):
        """Victory should be recognized at multiple rotation angles."""
        base = _raw_victory()
        cx, cy = 0.5 * _SCALE, 0.8 * _SCALE
        for angle_deg in [0, 30, 60, -30, -60, 90, -90]:
            rotated = _rotate_landmarks(base, angle_deg, cx, cy)
            gesture, _ = classify_gesture_full(
                rotated, None, None, 0.0, 0.0, 0.0, 0.0, 0.0)
            self.assertEqual(gesture, "胜利",
                             f"Victory failed at {angle_deg}°: got {gesture}")

    def test_same_landmarks_classify_identically_for_left_and_right(self):
        results = []
        for handness in (0, 1):
            reset_hand_smoother(handness)
            results.append(classify_gesture_full(
                _raw_pinch(), None, None, 0.0, 0.0, 0.5, 0.5, 0.0,
                handness=handness,
            ))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], ('捏合', False))


class TestGestureStabilizer(unittest.TestCase):

    def test_candidate_change_restarts_count(self):
        stabilizer = GestureStabilizer()
        self.assertEqual(stabilizer.update(1, '捏合', 0.00), '无')
        self.assertEqual(stabilizer.update(1, '握拳', 0.04), '无')
        self.assertEqual(stabilizer.update(1, '捏合', 0.08), '无')
        self.assertEqual(stabilizer.update(1, '捏合', 0.15), '捏合')

    def test_left_and_right_candidates_are_independent(self):
        stabilizer = GestureStabilizer()
        self.assertEqual(stabilizer.update(0, '捏合', 0.00), '无')
        self.assertEqual(stabilizer.update(1, '握拳', 0.00), '无')
        self.assertEqual(stabilizer.update(0, '捏合', 0.07), '捏合')
        self.assertEqual(stabilizer.update(1, '握拳', 0.07), '握拳')

    def test_reset_after_hand_loss_requires_restabilization(self):
        stabilizer = GestureStabilizer()
        stabilizer.update(0, '捏合', 0.00)
        self.assertEqual(stabilizer.update(0, '捏合', 0.07), '捏合')
        stabilizer.reset(0)
        self.assertEqual(stabilizer.update(0, '捏合', 0.08), '无')

    def test_control_gestures_require_deliberate_hold(self):
        stabilizer = GestureStabilizer()
        for frame in range(6):
            self.assertEqual(
                stabilizer.update(1, CONTROL_DISABLE_GESTURE, frame * 0.10), '无')
        self.assertEqual(
            stabilizer.update(1, CONTROL_DISABLE_GESTURE, 1.01),
            CONTROL_DISABLE_GESTURE,
        )

        stabilizer.reset(1)
        for timestamp in (0.00, 0.10, 0.20):
            self.assertEqual(
                stabilizer.update(1, CONTROL_ENABLE_GESTURE, timestamp), '无')
        self.assertEqual(
            stabilizer.update(1, CONTROL_ENABLE_GESTURE, 0.31),
            CONTROL_ENABLE_GESTURE,
        )

    def test_primary_hand_normalization(self):
        self.assertEqual(normalize_primary_hand('LEFT'), 'left')
        self.assertEqual(normalize_primary_hand(' right '), 'right')
        self.assertEqual(normalize_primary_hand('unexpected'), 'right')

    def test_hand_loss_clears_pinch_and_motion_history_for_only_that_hand(self):
        left = get_smoother(0, reset=True)
        right = get_smoother(1, reset=True)
        left.update_pinch_state(True)
        right.update_pinch_state(True)
        reset_hand_smoother(0)
        new_left = get_smoother(0)
        self.assertIsNot(left, new_left)
        self.assertFalse(new_left.pinch_active)
        self.assertIs(right, get_smoother(1))
        self.assertTrue(right.pinch_active)
if __name__ == '__main__':
    unittest.main()
