import numpy as np

from src.gesture_dataset.baseline_classifier import (
    DistanceEma,
    GestureCentroidClassifier,
    TemporalGestureGate,
    normalize_frames,
)


def synthetic_hand():
    hand = np.zeros((21, 3), dtype=np.float32)
    for index in range(21):
        hand[index] = (index % 5 - 2, -(index // 5), index * 0.02)
    hand[0] = (0, 0, 0)
    hand[5] = (-1.0, -1.5, 0.1)
    hand[9] = (0.0, -2.0, 0.2)
    hand[13] = (1.0, -1.5, 0.1)
    hand[17] = (1.5, -0.8, 0.0)
    return hand


def test_normalization_is_translation_scale_rotation_invariant():
    original = synthetic_hand()
    theta = 0.73
    rotation = np.array([[np.cos(theta), -np.sin(theta)],
                         [np.sin(theta), np.cos(theta)]])
    transformed = original.copy()
    transformed[:, :2] = original[:, :2] @ rotation.T * 3.7 + (140, 220)
    transformed[:, 2] = original[:, 2] * 3.7 + 4.0
    a = normalize_frames(original[None], handedness=1, use_z=True)
    b = normalize_frames(transformed[None], handedness=1, use_z=True)
    np.testing.assert_allclose(a, b, atol=1e-5)


def test_left_mirror_maps_to_same_feature_convention():
    right = synthetic_hand()
    left = right.copy()
    left[:, 0] *= -1
    right_feature = normalize_frames(right[None], handedness=1, use_z=True)
    left_feature = normalize_frames(left[None], handedness=0, use_z=True)
    np.testing.assert_allclose(right_feature, left_feature, atol=1e-6)


def test_classifier_prediction_and_distance_smoothing():
    hand = synthetic_hand()
    feature = normalize_frames(hand[None], handedness=1, use_z=True)[0]
    classifier = GestureCentroidClassifier(
        labels=["target", "other"],
        centroids=np.stack([feature, feature + 2.0]),
        use_z=True,
    )
    prediction = classifier.predict(hand, handedness=1)
    assert prediction.label == "target"
    assert prediction.relative_margin > 0.9

    smoother = DistanceEma(alpha=0.5)
    np.testing.assert_allclose(smoother.update("right", [2.0, 4.0]), [2.0, 4.0])
    np.testing.assert_allclose(smoother.update("right", [0.0, 2.0]), [1.0, 3.0])
    smoother.retain([])
    np.testing.assert_allclose(smoother.update("right", [5.0, 7.0]), [5.0, 7.0])


def test_multi_prototype_model_and_temporal_gate():
    hand = synthetic_hand()
    feature = normalize_frames(hand[None], handedness=1, use_z=True)[0]
    classifier = GestureCentroidClassifier(
        labels=["target", "other"],
        centroids=np.stack([feature, feature + 3.0]),
        prototypes=np.stack([feature, feature + 0.1, feature + 3.0]),
        prototype_labels=["target", "target", "other"],
        neighbors_per_class=2,
        use_z=True,
    )
    prediction = classifier.predict(hand, handedness=1)
    assert classifier.model_type == "multi_prototype"
    assert prediction.label == "target"

    gate = TemporalGestureGate(min_margin=0.15, dwell_frames=3, release_frames=2)
    assert gate.update("right", prediction) == "unknown"
    assert gate.update("right", prediction) == "unknown"
    assert gate.update("right", prediction) == "target"
    weak = classifier.prediction_from_distances([1.0, 1.01])
    assert gate.update("right", weak) == "target"
    assert gate.update("right", weak) == "unknown"
