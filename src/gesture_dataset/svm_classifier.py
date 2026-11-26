"""Pure NumPy inference for the geometric RBF-SVM gesture model.

Training uses scikit-learn on the PC, but the exported ``.npz`` contains all
support vectors and coefficients needed by this module.  Runtime inference
therefore keeps the same lightweight NumPy-only dependency surface as the
earlier centroid baselines.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import numpy as np

from .baseline_classifier import BaselinePrediction, GestureCentroidClassifier


SVM_MODEL_TYPE = "rbf_svm_v3"
GEOMETRY_FEATURE_VERSION = "pairwise_distance_xy_v1"
KEYPOINT_LAYOUT = "wrist_thumb_index_middle_ring_little_21"
DEFAULT_COMPATIBLE_SOURCES = ("mediapipe", "gold")
PAIR_ROWS, PAIR_COLS = np.triu_indices(21, k=1)
GEOMETRY_FEATURE_DIMENSIONS = len(PAIR_ROWS)


def geometry_features(landmarks: np.ndarray) -> np.ndarray:
    """Create translation/scale/rotation/mirror-invariant hand geometry.

    MediaPipe's stored z coordinate currently has a different scale from x/y,
    so v3 deliberately uses normalized 2-D pairwise landmark distances.  All
    210 distances are retained; finger angles and length ratios are implicit in
    this complete distance representation.
    """
    points = np.asarray(landmarks, dtype=np.float64)
    if points.shape in ((21, 2), (21, 3)):
        points = points[None, ...]
    if (points.ndim != 3 or points.shape[1] != 21 or
            points.shape[2] not in (2, 3)):
        raise ValueError(f"expected [T,21,2|3], got {points.shape}")
    xy = points[:, :, :2].copy()
    xy -= xy[:, :1, :]
    palm_indices = np.asarray([5, 9, 13, 17], dtype=np.int64)
    palm_scale = np.mean(
        np.linalg.norm(xy[:, palm_indices, :], axis=2), axis=1)
    if np.any(~np.isfinite(palm_scale)) or np.any(palm_scale <= 1e-6):
        raise ValueError("invalid palm scale")
    xy /= palm_scale[:, None, None]
    features = np.linalg.norm(
        xy[:, PAIR_ROWS, :] - xy[:, PAIR_COLS, :], axis=2)
    if not np.all(np.isfinite(features)):
        raise ValueError("non-finite geometry features")
    return features.astype(np.float32)


class GestureSvmClassifier:
    """RBF-SVM classifier exported from scikit-learn for NumPy inference."""

    def __init__(
            self,
            labels: Sequence[str],
            feature_mean: np.ndarray,
            feature_scale: np.ndarray,
            support_vectors: np.ndarray,
            dual_coef: np.ndarray,
            intercept: np.ndarray,
            n_support: np.ndarray,
            gamma: float,
            ood_centers: np.ndarray,
            ood_center_labels: np.ndarray,
            ood_thresholds: np.ndarray,
            feature_version: str = GEOMETRY_FEATURE_VERSION,
            keypoint_layout: str = KEYPOINT_LAYOUT,
            compatible_sources: Sequence[str] = DEFAULT_COMPATIBLE_SOURCES):
        self.labels = tuple(str(label) for label in labels)
        self.feature_mean = np.asarray(feature_mean, dtype=np.float32)
        self.feature_scale = np.asarray(feature_scale, dtype=np.float32)
        self.support_vectors = np.asarray(support_vectors, dtype=np.float32)
        self.dual_coef = np.asarray(dual_coef, dtype=np.float32)
        self.intercept = np.asarray(intercept, dtype=np.float32)
        self.n_support = np.asarray(n_support, dtype=np.int64)
        self.gamma = float(gamma)
        self.ood_centers = np.asarray(ood_centers, dtype=np.float32)
        self.ood_center_labels = np.asarray(ood_center_labels, dtype=np.int64)
        self.ood_thresholds = np.asarray(ood_thresholds, dtype=np.float32)
        self.feature_version = str(feature_version)
        self.keypoint_layout = str(keypoint_layout)
        self.compatible_sources = tuple(
            str(source) for source in compatible_sources)
        self._validate()

    @property
    def model_type(self) -> str:
        return SVM_MODEL_TYPE

    @property
    def measurement_dimensions(self) -> int:
        # SVM class costs followed by one OOD ratio per class.
        return 2 * len(self.labels)

    def _validate(self) -> None:
        class_count = len(self.labels)
        pair_count = class_count * (class_count - 1) // 2
        if class_count < 2 or len(set(self.labels)) != class_count:
            raise ValueError("SVM model requires at least two unique labels")
        expected = (GEOMETRY_FEATURE_DIMENSIONS,)
        if self.feature_version != GEOMETRY_FEATURE_VERSION:
            raise ValueError(
                f"unsupported SVM feature version: {self.feature_version}")
        if self.keypoint_layout != KEYPOINT_LAYOUT:
            raise ValueError(f"unsupported keypoint layout: {self.keypoint_layout}")
        if (not self.compatible_sources or
                not set(self.compatible_sources).issubset(
                    set(DEFAULT_COMPATIBLE_SOURCES))):
            raise ValueError(
                f"invalid compatible sources: {self.compatible_sources}")
        if self.feature_mean.shape != expected or self.feature_scale.shape != expected:
            raise ValueError("invalid SVM feature scaler shape")
        if np.any(self.feature_scale <= 0) or not np.all(
                np.isfinite(self.feature_mean)) or not np.all(
                    np.isfinite(self.feature_scale)):
            raise ValueError("invalid SVM feature scaler values")
        support_count = int(np.sum(self.n_support))
        if self.n_support.shape != (class_count,) or support_count < 1:
            raise ValueError("invalid SVM support counts")
        if self.support_vectors.shape != (
                support_count, GEOMETRY_FEATURE_DIMENSIONS):
            raise ValueError("invalid SVM support vector shape")
        if self.dual_coef.shape != (class_count - 1, support_count):
            raise ValueError("invalid SVM dual coefficient shape")
        if self.intercept.shape != (pair_count,):
            raise ValueError("invalid SVM intercept shape")
        if not np.isfinite(self.gamma) or self.gamma <= 0:
            raise ValueError("invalid SVM gamma")
        if self.ood_centers.ndim != 2 or self.ood_centers.shape[1] != expected[0]:
            raise ValueError("invalid OOD center shape")
        if self.ood_center_labels.shape != (len(self.ood_centers),):
            raise ValueError("invalid OOD center labels")
        if (np.any(self.ood_center_labels < 0) or
                np.any(self.ood_center_labels >= class_count)):
            raise ValueError("invalid OOD center class index")
        if self.ood_thresholds.shape != (class_count,) or np.any(
                self.ood_thresholds <= 0):
            raise ValueError("invalid OOD thresholds")
        arrays = (
            self.support_vectors, self.dual_coef, self.intercept,
            self.ood_centers, self.ood_thresholds,
        )
        if not all(np.all(np.isfinite(array)) for array in arrays):
            raise ValueError("SVM model contains NaN/Inf")

    @classmethod
    def load(cls, path: Path) -> "GestureSvmClassifier":
        with np.load(Path(path), allow_pickle=False) as data:
            required = {
                "model_type", "labels", "feature_version", "feature_mean",
                "feature_scale", "support_vectors", "dual_coef", "intercept",
                "n_support", "gamma", "ood_centers", "ood_center_labels",
                "ood_thresholds",
            }
            missing = required - set(data.files)
            if missing:
                raise ValueError(f"SVM model missing keys: {sorted(missing)}")
            model_type = str(data["model_type"].item())
            if model_type != SVM_MODEL_TYPE:
                raise ValueError(f"unsupported SVM model type: {model_type}")
            return cls(
                labels=data["labels"].tolist(),
                feature_version=str(data["feature_version"].item()),
                keypoint_layout=(str(data["keypoint_layout"].item())
                                 if "keypoint_layout" in data.files
                                 else KEYPOINT_LAYOUT),
                compatible_sources=(data["compatible_sources"].tolist()
                                    if "compatible_sources" in data.files
                                    else DEFAULT_COMPATIBLE_SOURCES),
                feature_mean=data["feature_mean"].copy(),
                feature_scale=data["feature_scale"].copy(),
                support_vectors=data["support_vectors"].copy(),
                dual_coef=data["dual_coef"].copy(),
                intercept=data["intercept"].copy(),
                n_support=data["n_support"].copy(),
                gamma=float(data["gamma"].item()),
                ood_centers=data["ood_centers"].copy(),
                ood_center_labels=data["ood_center_labels"].copy(),
                ood_thresholds=data["ood_thresholds"].copy(),
            )

    def _scaled_features(self, landmarks: np.ndarray) -> np.ndarray:
        features = geometry_features(landmarks)
        return ((features - self.feature_mean) /
                self.feature_scale).astype(np.float32)

    def _ovo_decisions(self, scaled_features: np.ndarray) -> np.ndarray:
        scaled_features = np.asarray(scaled_features, dtype=np.float32)
        squared = np.sum(
            (scaled_features[:, None, :] -
             self.support_vectors[None, :, :]) ** 2,
            axis=2)
        kernel = np.exp(-self.gamma * squared)
        starts = np.concatenate(([0], np.cumsum(self.n_support)))
        decisions = []
        pair_index = 0
        for first in range(len(self.labels)):
            first_slice = slice(starts[first], starts[first + 1])
            for second in range(first + 1, len(self.labels)):
                second_slice = slice(starts[second], starts[second + 1])
                first_term = (
                    kernel[:, first_slice] @
                    self.dual_coef[second - 1, first_slice])
                second_term = (
                    kernel[:, second_slice] @
                    self.dual_coef[first, second_slice])
                decisions.append(
                    first_term + second_term + self.intercept[pair_index])
                pair_index += 1
        return np.stack(decisions, axis=1)

    def _ovr_scores(self, scaled_features: np.ndarray) -> np.ndarray:
        decisions = self._ovo_decisions(scaled_features)
        sample_count = len(decisions)
        class_count = len(self.labels)
        votes = np.zeros((sample_count, class_count), dtype=np.float64)
        confidence_sums = np.zeros_like(votes)
        pair_index = 0
        for first in range(class_count):
            for second in range(first + 1, class_count):
                confidence = -decisions[:, pair_index]
                confidence_sums[:, first] -= confidence
                confidence_sums[:, second] += confidence
                choose_second = decisions[:, pair_index] < 0
                votes[~choose_second, first] += 1
                votes[choose_second, second] += 1
                pair_index += 1
        transformed = confidence_sums / (
            3.0 * (np.abs(confidence_sums) + 1.0))
        return (votes + transformed).astype(np.float32)

    def _ood_ratios(self, scaled_features: np.ndarray) -> np.ndarray:
        squared = np.sum(
            (scaled_features[:, None, :] - self.ood_centers[None, :, :]) ** 2,
            axis=2)
        ratios = []
        for class_index in range(len(self.labels)):
            class_squared = squared[:, self.ood_center_labels == class_index]
            if class_squared.shape[1] == 0:
                raise ValueError(f"class has no OOD centers: {self.labels[class_index]}")
            ratios.append(
                np.min(class_squared, axis=1) /
                self.ood_thresholds[class_index])
        return np.stack(ratios, axis=1).astype(np.float32)

    def measurements(self, landmarks: np.ndarray, handedness: int) -> np.ndarray:
        # handedness is validated for API parity and dataset diagnostics.  The
        # complete pairwise-distance feature itself is mirror invariant.
        if handedness not in (0, 1):
            raise ValueError(f"handedness must be 0 or 1, got {handedness}")
        scaled = self._scaled_features(landmarks)
        scores = self._ovr_scores(scaled)
        class_costs = len(self.labels) - scores
        return np.concatenate(
            [class_costs, self._ood_ratios(scaled)], axis=1)

    def distances(self, landmarks: np.ndarray, handedness: int) -> np.ndarray:
        """Compatibility alias returning one measurement vector per frame."""
        return self.measurements(landmarks, handedness)

    def prediction_from_measurements(
            self, measurements: np.ndarray) -> BaselinePrediction:
        values = np.asarray(measurements, dtype=np.float64)
        if values.ndim == 2:
            values = np.mean(values, axis=0)
        if values.shape != (self.measurement_dimensions,) or not np.all(
                np.isfinite(values)):
            raise ValueError("invalid SVM measurement vector")
        class_count = len(self.labels)
        costs = values[:class_count]
        ood_ratios = values[class_count:]
        order = np.argsort(costs)
        best = int(order[0])
        second = int(order[1])
        best_cost = float(costs[best])
        second_cost = float(costs[second])
        relative_margin = ((second_cost - best_cost) /
                           max(abs(second_cost), 1e-8))
        # A confident SVM result can still be far outside all known examples.
        # Force a weak prediction so TemporalGestureGate releases it as unknown.
        if float(ood_ratios[best]) > 1.0:
            relative_margin = 0.0
        return BaselinePrediction(
            label=self.labels[best],
            distance=float(ood_ratios[best]),
            second_label=self.labels[second],
            second_distance=float(ood_ratios[second]),
            relative_margin=float(np.clip(relative_margin, 0.0, 1.0)),
            distances={
                label: float(cost) for label, cost in zip(self.labels, costs)
            },
        )

    def prediction_from_distances(
            self, measurements: np.ndarray) -> BaselinePrediction:
        """Compatibility alias used by the existing live demo."""
        return self.prediction_from_measurements(measurements)

    def predict(self, landmarks: np.ndarray, handedness: int) -> BaselinePrediction:
        return self.prediction_from_measurements(
            self.measurements(landmarks, handedness))


def load_gesture_model(path: Path):
    """Load v3 SVM or either legacy centroid model without pickle."""
    path = Path(path)
    with np.load(path, allow_pickle=False) as data:
        model_type = (str(data["model_type"].item())
                      if "model_type" in data.files else "nearest_centroid")
    if model_type == SVM_MODEL_TYPE:
        return GestureSvmClassifier.load(path)
    return GestureCentroidClassifier.load(path)
