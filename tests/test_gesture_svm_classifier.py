from pathlib import Path

import numpy as np
import pytest

from src.gesture_dataset.svm_classifier import (
    GEOMETRY_FEATURE_DIMENSIONS,
    GEOMETRY_FEATURE_VERSION,
    GestureSvmClassifier,
    geometry_features,
    load_gesture_model,
)


def synthetic_hand():
    hand = np.zeros((21, 3), dtype=np.float32)
    hand[0] = (0.0, 0.0, 0.0)
    bases = [1, 5, 9, 13, 17]
    for finger, base in enumerate(bases):
        x = (finger - 2) * 0.45
        for offset in range(4):
            index = base + offset
            if index >= 21:
                break
            hand[index] = (x + offset * 0.03, -(offset + 1), offset * 0.1)
    return hand


def synthetic_model(ood_threshold=10_000.0):
    dimensions = GEOMETRY_FEATURE_DIMENSIONS
    return GestureSvmClassifier(
        labels=["a", "b", "c"],
        feature_mean=np.zeros(dimensions),
        feature_scale=np.ones(dimensions),
        support_vectors=np.stack([
            np.zeros(dimensions),
            np.ones(dimensions),
            np.full(dimensions, 2.0),
        ]),
        dual_coef=np.asarray([
            [1.0, -1.0, -0.5],
            [0.5, 1.0, -1.0],
        ]),
        intercept=np.zeros(3),
        n_support=np.ones(3, dtype=np.int64),
        gamma=0.01,
        ood_centers=np.stack([
            np.zeros(dimensions),
            np.ones(dimensions),
            np.full(dimensions, 2.0),
        ]),
        ood_center_labels=np.arange(3),
        ood_thresholds=np.full(3, ood_threshold),
    )


def test_geometry_features_are_similarity_and_mirror_invariant():
    original = synthetic_hand()
    angle = 0.71
    rotation = np.asarray([
        [np.cos(angle), -np.sin(angle)],
        [np.sin(angle), np.cos(angle)],
    ])
    transformed = original.copy()
    transformed[:, :2] = original[:, :2] @ rotation.T * 4.2 + (123, 456)
    mirrored = original.copy()
    mirrored[:, 0] *= -1

    reference = geometry_features(original)
    assert reference.shape == (1, GEOMETRY_FEATURE_DIMENSIONS)
    np.testing.assert_allclose(reference, geometry_features(transformed), atol=1e-5)
    np.testing.assert_allclose(reference, geometry_features(mirrored), atol=1e-6)


def test_svm_measurements_and_ood_rejection():
    model = synthetic_model()
    measurements = model.measurements(synthetic_hand(), handedness=1)
    assert measurements.shape == (1, 2 * len(model.labels))
    prediction = model.prediction_from_measurements(measurements)
    assert prediction.label in model.labels
    assert 0.0 <= prediction.relative_margin <= 1.0

    known = np.asarray([1.0, 3.0, 4.0, 0.5, 0.5, 0.5])
    assert model.prediction_from_measurements(known).relative_margin > 0
    outside = np.asarray([1.0, 3.0, 4.0, 1.01, 0.5, 0.5])
    assert model.prediction_from_measurements(outside).relative_margin == 0


def test_svm_npz_round_trip_and_generic_loader(tmp_path: Path):
    model = synthetic_model()
    path = tmp_path / "model.npz"
    np.savez_compressed(
        path,
        model_type=np.asarray(model.model_type),
        labels=np.asarray(model.labels),
        feature_version=np.asarray(GEOMETRY_FEATURE_VERSION),
        feature_mean=model.feature_mean,
        feature_scale=model.feature_scale,
        support_vectors=model.support_vectors,
        dual_coef=model.dual_coef,
        intercept=model.intercept,
        n_support=model.n_support,
        gamma=np.asarray(model.gamma),
        ood_centers=model.ood_centers,
        ood_center_labels=model.ood_center_labels,
        ood_thresholds=model.ood_thresholds,
    )
    loaded = load_gesture_model(path)
    assert loaded.model_type == "rbf_svm_v3"
    expected = model.measurements(synthetic_hand(), 1)
    np.testing.assert_allclose(loaded.measurements(synthetic_hand(), 1), expected)


def test_exported_numpy_scores_match_sklearn():
    sklearn = pytest.importorskip("sklearn")
    del sklearn
    from sklearn.svm import SVC

    random = np.random.default_rng(7)
    features = random.normal(size=(60, GEOMETRY_FEATURE_DIMENSIONS))
    labels = np.repeat(["a", "b", "c"], 20)
    features += np.repeat([0.0, 0.3, 0.6], 20)[:, None]
    reference = SVC(
        C=1.0, kernel="rbf", gamma=0.01,
        decision_function_shape="ovr").fit(features, labels)
    runtime = GestureSvmClassifier(
        labels=reference.classes_,
        feature_mean=np.zeros(GEOMETRY_FEATURE_DIMENSIONS),
        feature_scale=np.ones(GEOMETRY_FEATURE_DIMENSIONS),
        support_vectors=reference.support_vectors_,
        dual_coef=reference.dual_coef_,
        intercept=reference.intercept_,
        n_support=reference.n_support_,
        gamma=reference._gamma,
        ood_centers=np.stack([
            features[labels == label].mean(axis=0) for label in reference.classes_
        ]),
        ood_center_labels=np.arange(3),
        ood_thresholds=np.full(3, 1e9),
    )
    query = random.normal(size=(8, GEOMETRY_FEATURE_DIMENSIONS))
    expected = reference.decision_function(query)
    np.testing.assert_allclose(runtime._ovr_scores(query), expected, atol=1e-5)
