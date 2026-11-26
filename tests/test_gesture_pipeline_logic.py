#!/usr/bin/env python3
"""
Tests for src/gesture_pipeline_logic.py — 纯逻辑模块（无 RKNN 依赖）。
验证从 gesture_display.py 迁移过来的几何/分类/姿态判定的行为。

关键：本文件不导入 gesture_pipeline（RKNN），保证可在 PC 端 CI 上运行。
"""

import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sys
import os
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import gesture_pipeline_logic as gpl
import gesture_pipeline_mediapipe as gpmp
from gesture_dataset.baseline_classifier import BaselinePrediction
from gesture_pipeline_mediapipe import (
    BimanualGestureGate,
    GestureConfidenceTracker,
    GesturePipelineMediaPipe,
    Hand,
    PresenceControlGuard,
    learned_label_to_gesture,
    output_x_ratio,
    resolve_mediapipe_handness,
)


def _pose(kp_xy_pairs):
    """构造一个 17x3 = 51 长度的 pose flat array。kp_xy_pairs: {kp:(conf,x,y)}"""
    arr = np.zeros(17 * 3, dtype=np.float32)
    for kp, (c, x, y) in kp_xy_pairs.items():
        arr[kp * 3 + 0] = c
        arr[kp * 3 + 1] = x
        arr[kp * 3 + 2] = y
    return arr


class TestBoxIoU(unittest.TestCase):
    def test_identical_boxes_iou_one(self):
        self.assertAlmostEqual(gpl.box_iou(0, 0, 10, 10, 0, 0, 10, 10), 1.0)

    def test_non_overlap_zero(self):
        self.assertEqual(gpl.box_iou(0, 0, 10, 10, 20, 20, 30, 30), 0.0)

    def test_partial_overlap_between_zero_one(self):
        # 交集 100, 并集 100+100-100=100 → IoU=0.5
        self.assertAlmostEqual(gpl.box_iou(0, 0, 20, 20, 10, 10, 30, 30), 0.142857, places=4)

    def test_degenerate_zero_area_returns_zero(self):
        self.assertEqual(gpl.box_iou(0, 0, 0, 0, 0, 0, 10, 10), 0.0)


class TestHandActivation(unittest.TestCase):
    FRAME_H = 720

    def test_none_pose_returns_false_empty(self):
        active, sides = gpl.hand_activation_check(None, self.FRAME_H)
        self.assertFalse(active)
        self.assertEqual(sides, [])

    def test_left_wrist_above_elbow_activates_left(self):
        margin_px = gpl.WRIST_ABOVE_ELBOW_MARGIN * self.FRAME_H  # 36
        pose = _pose({
            gpl.KP_LEFT_ELBOW:  (1.0, 100, 300),
            gpl.KP_LEFT_WRIST:  (1.0, 100, 300 - margin_px - 10),
        })
        active, sides = gpl.hand_activation_check(pose, self.FRAME_H)
        self.assertTrue(active)
        self.assertIn(0, sides)
        self.assertNotIn(1, sides)

    def test_right_hand_when_right_raised(self):
        margin_px = gpl.WRIST_ABOVE_ELBOW_MARGIN * self.FRAME_H
        pose = _pose({
            gpl.KP_RIGHT_ELBOW: (1.0, 500, 400),
            gpl.KP_RIGHT_WRIST: (1.0, 500, 400 - margin_px * 2),
        })
        active, sides = gpl.hand_activation_check(pose, self.FRAME_H)
        self.assertTrue(active)
        self.assertEqual(sides, [1])

    def test_both_hands_when_both_raised(self):
        margin_px = gpl.WRIST_ABOVE_ELBOW_MARGIN * self.FRAME_H
        pose = _pose({
            gpl.KP_LEFT_ELBOW:  (1.0, 100, 400),
            gpl.KP_LEFT_WRIST:  (1.0, 100, 400 - margin_px - 5),
            gpl.KP_RIGHT_ELBOW: (1.0, 600, 400),
            gpl.KP_RIGHT_WRIST: (1.0, 600, 400 - margin_px - 5),
        })
        active, sides = gpl.hand_activation_check(pose, self.FRAME_H)
        self.assertTrue(active)
        self.assertEqual(sorted(sides), [0, 1])

    def test_low_confidence_keypoint_ignored(self):
        pose = _pose({
            gpl.KP_LEFT_ELBOW:  (0.1, 100, 400),   # too low
            gpl.KP_LEFT_WRIST:  (1.0, 100, 100),
        })
        active, sides = gpl.hand_activation_check(pose, self.FRAME_H)
        self.assertFalse(active)

    def test_wrist_barely_above_elbow_no_active(self):
        # 差距小于 margin 不算激活
        margin_px = gpl.WRIST_ABOVE_ELBOW_MARGIN * self.FRAME_H
        pose = _pose({
            gpl.KP_LEFT_ELBOW:  (1.0, 100, 300),
            gpl.KP_LEFT_WRIST:  (1.0, 100, 300 - margin_px + 5),  # 不足
        })
        active, _ = gpl.hand_activation_check(pose, self.FRAME_H)
        self.assertFalse(active)


class TestGetHandWristXY(unittest.TestCase):
    def test_returns_dict_with_both_sides(self):
        pose = _pose({
            gpl.KP_LEFT_WRIST:  (1.0, 12.0, 34.0),
            gpl.KP_RIGHT_WRIST: (0.95, 56.0, 78.0),
        })
        wrists = gpl.get_hand_wrist_xy(pose)
        self.assertEqual(len(wrists), 2)
        self.assertEqual(wrists[0], (12.0, 34.0))
        self.assertEqual(wrists[1], (56.0, 78.0))

    def test_low_conf_side_dropped(self):
        pose = _pose({
            gpl.KP_LEFT_WRIST:  (0.1, 12.0, 34.0),
            gpl.KP_RIGHT_WRIST: (0.9, 56.0, 78.0),
        })
        wrists = gpl.get_hand_wrist_xy(pose)
        self.assertEqual(len(wrists), 1)
        self.assertIn(1, wrists)

    def test_none_pose_returns_empty(self):
        self.assertEqual(gpl.get_hand_wrist_xy(None), {})


class TestClassifyGesture(unittest.TestCase):
    def _hand(self, useful, handness, gesture):
        return gpl._FakeHand(useful, handness, gesture)

    def test_not_useful_returns_none(self):
        self.assertEqual(gpl.classify_gesture(self._hand(False, 1, 'fist')), 'none')

    def test_known_gesture_passthrough(self):
        self.assertEqual(
            gpl.classify_gesture(self._hand(True, 1, 'fist')), 'fist')

    def test_unknown_falls_back_to_open_palm(self):
        self.assertEqual(
            gpl.classify_gesture(self._hand(True, 0, 'Unknown')), 'open_palm')

    def test_unmapped_label_lowercased(self):
        # 未在 GESTURE_MAP 中的某自定义标签 → 小写后回退
        out = gpl.classify_gesture(self._hand(True, 1, 'NewGesture'))
        self.assertEqual(out, 'newgesture')

    def test_all_mapped_preserve_name(self):
        for label in gpl.GESTURE_MAP:
            out = gpl.classify_gesture(self._hand(True, 1, label))
            self.assertEqual(out, gpl.GESTURE_MAP[label])


class TestCorrectHandnessByPose(unittest.TestCase):
    def test_none_pose_passes_through(self):
        boxes = [(10, 10, 50, 50, 0), (100, 10, 140, 50, 1)]
        self.assertEqual(gpl.correct_handness_by_pose(boxes, None), boxes)

    def test_no_pose_wrists_passes_through(self):
        boxes = [(10, 10, 50, 50, 0)]
        pose = _pose({})  # 全 0 → 无有效腕 < 0.3 阈值
        # 注意：全 0 数组的 conf 都为 0，所以 get_hand_wrist_xy 返回 {};
        # 函数应直通返回副本
        out = gpl.correct_handness_by_pose(boxes, pose)
        self.assertEqual(out, boxes)

    def test_nearest_box_assigned_to_handness(self):
        # 左腕 (30, 30)、右腕 (300, 30)
        pose = _pose({
            gpl.KP_LEFT_WRIST:  (1.0, 30.0, 30.0),
            gpl.KP_RIGHT_WRIST: (1.0, 300.0, 30.0),
        })
        # 框 A 中心 (30,30) — 应该标 handness=0
        # 框 B 中心 (280,30) — 应该标 handness=1
        boxes = [((20, 20, 40, 40, 1)),    # 故意标错为 1
                 ((260, 20, 300, 40, 0))]   # 故意标错为 0
        out = gpl.correct_handness_by_pose(boxes, pose)

        # 找到原 box A 的修正结果
        a = next(b for b in out if b[:4] == (20, 20, 40, 40))
        b = next(b for b in out if b[:4] == (260, 20, 300, 40))
        self.assertEqual(a[4], 0)
        self.assertEqual(b[4], 1)

    def test_only_one_wrist_present(self):
        # 仅左腕有效；另一框保留原 handness
        pose = _pose({gpl.KP_LEFT_WRIST: (1.0, 30.0, 30.0)})
        boxes = [(20, 20, 40, 40, 7), (260, 20, 300, 40, 7)]
        out = gpl.correct_handness_by_pose(boxes, pose)
        # 第一个被修正为 handness=0；另一个保留 7
        self.assertIn((20, 20, 40, 40, 0), out)
        self.assertIn((260, 20, 300, 40, 7), out)

    def test_empty_boxes(self):
        self.assertEqual(gpl.correct_handness_by_pose([], None), [])


def _hand_landmarks(wrist, idx_mcp, mid_mcp, pinky_mcp):
    """构造一个 (21, 2) 关键点数组，只精确设置 handedness 判断用到的
    4 个点（0=WRIST, 5=INDEX_MCP, 9=MIDDLE_MCP, 17=PINKY_MCP），其余
    17 个点填充为围绕手腕的占位值（不参与几何判断，只是让 shape 合法）。
    """
    lm = np.tile(np.asarray(wrist, dtype=np.float64), (21, 1))
    lm[0] = wrist
    lm[5] = idx_mcp
    lm[9] = mid_mcp
    lm[17] = pinky_mcp
    return lm


class TestEstimateHandednessFromLandmarks(unittest.TestCase):
    """图像坐标系 X 向右为正、Y 向下为正（标准 OpenCV/图像坐标）。
    手掌正面朝摄像头、手指朝上时：右手食指(拇指侧)在图像左边、小指在右边；
    左手相反——这个几何构造关系本身是理论推导，不依赖硬件。

    但"这个几何构造对应的 handness 数字标签是0还是1"这件事，理论推导
    靠不住：实际取决于 Rock5A 摄像头有没有额外镜像/旋转，这一点已经在
    真机上用明确伸出已知左/右手验证过——norm_cross>0 对应左手(0)，
    跟本文件最初写的 1=右手/0=左手 推测方向相反，以实机结果为准。
    """

    def test_palm_facing_camera_right_hand(self):
        lm = _hand_landmarks(
            wrist=(100, 200), idx_mcp=(80, 100),
            mid_mcp=(100, 90), pinky_mcp=(130, 110))
        result = gpl.estimate_handedness_from_landmarks(lm)
        self.assertIsNotNone(result)
        handness, confidence = result
        self.assertEqual(handness, 0)
        self.assertGreater(confidence, 0.0)

    def test_palm_facing_camera_left_hand(self):
        lm = _hand_landmarks(
            wrist=(100, 200), idx_mcp=(120, 100),
            mid_mcp=(100, 90), pinky_mcp=(70, 110))
        result = gpl.estimate_handedness_from_landmarks(lm)
        self.assertIsNotNone(result)
        handness, confidence = result
        self.assertEqual(handness, 1)
        self.assertGreater(confidence, 0.0)

    def test_scale_invariant(self):
        """同一只手，关键点整体放大10倍，判断结果应该不变（几何量纲无关）。"""
        lm_small = _hand_landmarks(
            wrist=(10, 20), idx_mcp=(8, 10),
            mid_mcp=(10, 9), pinky_mcp=(13, 11))
        lm_large = lm_small * 10.0
        r_small = gpl.estimate_handedness_from_landmarks(lm_small)
        r_large = gpl.estimate_handedness_from_landmarks(lm_large)
        self.assertIsNotNone(r_small)
        self.assertIsNotNone(r_large)
        self.assertEqual(r_small[0], r_large[0])
        self.assertAlmostEqual(r_small[1], r_large[1], places=6)

    def test_side_facing_camera_returns_none(self):
        """手侧对摄像头时手掌纵轴/横轴接近共线，叉积趋近0，落入判断盲区。"""
        lm = _hand_landmarks(
            wrist=(100, 200), idx_mcp=(100, 150),
            mid_mcp=(100, 90), pinky_mcp=(101, 148))
        self.assertIsNone(gpl.estimate_handedness_from_landmarks(lm))

    def test_none_landmarks_returns_none(self):
        self.assertIsNone(gpl.estimate_handedness_from_landmarks(None))

    def test_too_few_points_returns_none(self):
        lm = np.zeros((10, 2), dtype=np.float64)
        self.assertIsNone(gpl.estimate_handedness_from_landmarks(lm))

    def test_degenerate_zero_scale_returns_none(self):
        """wrist 与 mid_mcp 重合（手掌纵轴长度为0）时不应该除零崩溃。"""
        lm = _hand_landmarks(
            wrist=(100, 100), idx_mcp=(80, 100),
            mid_mcp=(100, 100), pinky_mcp=(130, 110))
        self.assertIsNone(gpl.estimate_handedness_from_landmarks(lm))


class TestPipelineCoordinateContract(unittest.TestCase):
    def test_mediapipe_handedness_can_swap_for_raw_camera(self):
        self.assertEqual(resolve_mediapipe_handness('Right', swap=False), 1)
        self.assertEqual(resolve_mediapipe_handness('Right', swap=True), 0)
        self.assertEqual(resolve_mediapipe_handness('Left', swap=True), 1)

    def test_user_facing_x_mirrors_only_raw_camera_coordinates(self):
        self.assertAlmostEqual(output_x_ratio(200, 1000, False, True), 0.8)
        self.assertAlmostEqual(output_x_ratio(200, 1000, True, True), 0.2)
        self.assertAlmostEqual(output_x_ratio(200, 1000, False, False), 0.2)


class _FakeLearnedRuntime:
    model_type = 'rbf_svm_v3'

    def __init__(self, label):
        self.label = label

    def update(self, handedness, landmarks):
        prediction = BaselinePrediction(
            label=self.label,
            distance=0.2,
            second_label='none',
            second_distance=0.8,
            relative_margin=0.8,
            distances={self.label: 0.1, 'none': 0.9},
        )
        return SimpleNamespace(
            gesture=learned_label_to_gesture(self.label),
            prediction=prediction,
        )

    def reset(self, key=None):
        pass


class TestLearnedMediaPipeClassifierIntegration(unittest.TestCase):
    @staticmethod
    def hand():
        hand = Hand(1)
        landmarks = np.zeros((21, 3), dtype=np.float32)
        for index in range(21):
            landmarks[index, 0] = 400 + (index % 5) * 24
            landmarks[index, 1] = 200 + (index // 5) * 32
        hand.lm = landmarks
        hand.useful = True
        hand.cx = int(np.mean(landmarks[:, 0]))
        hand.cy = int(np.mean(landmarks[:, 1]))
        hand.x1, hand.y1 = 380, 180
        hand.x2, hand.y2 = 520, 360
        return hand

    def test_label_mapping_covers_all_training_classes(self):
        expected = {
            'none': '无', 'open_palm': '张开手掌', 'fist': '握拳',
            'pinch': '捏合', 'ok': 'OK', 'victory': '胜利',
            'thumb_up': '大拇指朝上', 'index_curl': '食指弯曲',
        }
        self.assertEqual(
            {label: learned_label_to_gesture(label) for label in expected},
            expected)

    def test_learned_result_replaces_rule_result_in_formal_path(self):
        pipeline = GesturePipelineMediaPipe(use_learned_model=False)
        pipeline._learned_runtime = _FakeLearnedRuntime('thumb_up')
        hand = self.hand()
        with patch.object(gpmp, 'classify_gesture_full',
                          return_value=('握拳', False)), \
                patch.object(gpmp, 'compute_gesture_match_scores',
                             return_value={}), \
                patch.object(gpmp.time, 'time', side_effect=(1.0, 1.2, 1.4)):
            first = pipeline._classify_hand(hand)
            second = pipeline._classify_hand(hand)
            third = pipeline._classify_hand(hand)
        self.assertEqual(first[0], '无')
        self.assertEqual(second[0], '无')
        self.assertEqual(third[0], '大拇指朝上')
        self.assertTrue(third[1])
        self.assertGreater(third[2], 0.0)

    def test_explicit_rule_mode_preserves_fallback(self):
        pipeline = GesturePipelineMediaPipe(use_learned_model=False)
        hand = self.hand()
        with patch.object(gpmp, 'classify_gesture_full',
                          return_value=('握拳', False)), \
                patch.object(gpmp, 'compute_gesture_match_scores',
                             return_value={'握拳': 0.9}), \
                patch.object(gpmp.time, 'time', side_effect=(1.0, 1.1)):
            pipeline._classify_hand(hand)
            result = pipeline._classify_hand(hand)
        self.assertEqual(pipeline.classifier_backend, 'rules')
        self.assertEqual(result[0], '握拳')
        self.assertFalse(result[1])


class TestGestureConfidenceTracker(unittest.TestCase):
    def test_confidence_uses_signal_quality_and_temporal_stability(self):
        tracker = GestureConfidenceTracker()
        first = tracker.update(1, '捏合', 0.9, 1.0)
        stable = tracker.update(1, '捏合', 0.9, 1.4)
        self.assertGreater(stable, first)
        self.assertLessEqual(stable, 0.9)
        self.assertEqual(tracker.update(1, '无', 1.0, 1.5), 0.0)

    def test_hand_loss_reset_drops_stale_temporal_confidence(self):
        tracker = GestureConfidenceTracker()
        first = tracker.update(1, '握拳', 0.9, 1.0)
        tracker.update(1, '握拳', 0.9, 1.4)
        tracker.reset(1)
        reentered = tracker.update(1, '握拳', 0.9, 5.0)
        self.assertAlmostEqual(reentered, first)


class TestBimanualGestureGate(unittest.TestCase):
    @staticmethod
    def sample(gesture, x, y, confidence=0.9, sample_time=1.0):
        return {'gesture': gesture, 'x': x, 'y': y,
                'confidence': confidence, 'sample_time': sample_time}

    def test_scale_requires_confidence_space_and_entry_dwell(self):
        gate = BimanualGestureGate()
        left = self.sample('捏合', 0.25, 0.5, sample_time=1.0)
        right = self.sample('捏合', 0.75, 0.5, sample_time=1.0)
        self.assertEqual(gate.update(left, right, 1.0)[0], 'none')
        left['sample_time'] = right['sample_time'] = 1.1
        self.assertEqual(gate.update(left, right, 1.1)[0], 'none')
        left['sample_time'] = right['sample_time'] = 1.2
        action, meta = gate.update(left, right, 1.2)
        self.assertEqual(action, 'scale_drag')
        self.assertEqual(meta['state'], 'active')

    def test_rejects_low_confidence_out_of_sync_and_overlapping_hands(self):
        gate = BimanualGestureGate()
        low = self.sample('捏合', 0.2, 0.5, confidence=0.4)
        right = self.sample('捏合', 0.8, 0.5)
        self.assertEqual(gate.update(low, right, 1.0)[1]['reason'], 'low_confidence')
        left = self.sample('捏合', 0.2, 0.5, sample_time=1.0)
        late = self.sample('捏合', 0.8, 0.5, sample_time=1.3)
        self.assertEqual(gate.update(left, late, 1.3)[1]['reason'], 'out_of_sync')
        overlap = self.sample('捏合', 0.24, 0.5, sample_time=1.0)
        self.assertEqual(gate.update(left, overlap, 1.0)[1]['reason'], 'spatial_gate')


class TestPresenceControlGuard(unittest.TestCase):
    def test_no_hand_suspends_then_disables_without_five_second_surprise(self):
        guard = PresenceControlGuard(suspend_after_s=2.0, disable_after_s=45.0)
        self.assertEqual(guard.update(False, True, 10.0)[:2], (True, False))
        self.assertEqual(guard.update(False, True, 13.0)[:2], (True, True))
        self.assertEqual(guard.update(True, True, 20.0)[:2], (True, False))
        guard.update(False, True, 30.0)
        enabled, suspended, _ = guard.update(False, True, 75.0)
        self.assertFalse(enabled)
        self.assertFalse(suspended)


if __name__ == '__main__':
    unittest.main()
