import numpy as np

from src.gesture_dataset.baseline_classifier import BaselinePrediction
from src.gesture_dataset.learned_runtime import (
    LearnedGestureRuntime,
    learned_label_to_gesture,
    prepare_landmarks,
)
from src.gesture_dataset.svm_classifier import geometry_features


class FakeSwitchClassifier:
    model_type = "rbf_svm_v3"
    labels = ("open_palm", "fist")
    compatible_sources = ("mediapipe", "gold")

    def distances(self, landmarks, handedness):
        marker = int(round(float(np.asarray(landmarks)[0, 0])))
        if marker == 0:
            return np.asarray([0.1, 1.0, 0.2, 0.2], dtype=np.float32)
        return np.asarray([1.0, 0.1, 0.2, 0.2], dtype=np.float32)

    def prediction_from_distances(self, values):
        values = np.asarray(values, dtype=np.float64)
        if values.ndim == 2:
            values = values.mean(axis=0)
        costs = values[:2]
        order = np.argsort(costs)
        best, second = int(order[0]), int(order[1])
        return BaselinePrediction(
            label=self.labels[best],
            distance=float(values[2 + best]),
            second_label=self.labels[second],
            second_distance=float(values[2 + second]),
            relative_margin=float(
                (costs[second] - costs[best]) / max(abs(costs[second]), 1e-8)),
            distances={label: float(value)
                       for label, value in zip(self.labels, costs)},
        )


def pose(marker):
    values = np.zeros((21, 2), dtype=np.float32)
    values[0, 0] = marker
    values[5] = (1, 1)
    values[9] = (2, 2)
    values[13] = (3, 1)
    values[17] = (4, 1)
    return values


def test_rtmpose_xy_and_mediapipe_xyz_have_identical_geometry():
    xy = pose(0)
    xyz = prepare_landmarks(xy)
    assert xyz.shape == (21, 3)
    np.testing.assert_allclose(
        geometry_features(xy), geometry_features(xyz), atol=1e-7)


def test_confident_action_switch_is_accepted_on_second_new_frame():
    runtime = LearnedGestureRuntime(
        FakeSwitchClassifier(), source_pipeline="gold",
        ema_alpha=0.55, dwell_frames=2, release_frames=6)
    assert runtime.update(1, pose(0)).gesture == "无"
    assert runtime.update(1, pose(0)).gesture == "张开手掌"

    first_new = runtime.update(1, pose(1))
    second_new = runtime.update(1, pose(1))
    assert first_new.fast_switch is True
    assert first_new.gesture == "无"
    assert second_new.gesture == "握拳"


def test_runtime_reset_requires_fresh_two_frame_confirmation():
    runtime = LearnedGestureRuntime(
        FakeSwitchClassifier(), source_pipeline="mediapipe")
    runtime.update(0, pose(0))
    assert runtime.update(0, pose(0)).gesture == "张开手掌"
    runtime.reset(0)
    assert runtime.update(0, pose(0)).gesture == "无"


def test_protocol_mapping_is_shared_across_backends():
    assert learned_label_to_gesture("thumb_up") == "大拇指朝上"
    assert learned_label_to_gesture("victory") == "胜利"
    assert learned_label_to_gesture("not-a-label") == "无"
