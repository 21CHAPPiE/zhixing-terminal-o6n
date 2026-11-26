"""Lightweight NumPy inference for the experimental centroid classifier."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Sequence

import numpy as np


PALM_INDICES = np.array([5, 9, 13, 17], dtype=np.int64)
MIDDLE_MCP = 9
TARGET_ANGLE = -np.pi / 2.0
FEATURE_VERSION = "wrist_scale_mirror_rotate_v1"


def normalize_frames(landmarks: np.ndarray, handedness: int,
                     use_z: bool) -> np.ndarray:
    """Convert raw landmark frames into the feature space used for training."""
    landmarks = np.asarray(landmarks, dtype=np.float64)
    if landmarks.ndim != 3 or landmarks.shape[1:] != (21, 3):
        raise ValueError(f"expected [T,21,3], got {landmarks.shape}")
    if handedness not in (0, 1):
        raise ValueError(f"handedness must be 0 or 1, got {handedness}")
    dimensions = 3 if use_z else 2
    points = landmarks[:, :, :dimensions].copy()
    points -= points[:, :1, :]

    palm_scale = np.mean(
        np.linalg.norm(points[:, PALM_INDICES, :2], axis=2), axis=1)
    if np.any(~np.isfinite(palm_scale)) or np.any(palm_scale <= 1e-6):
        raise ValueError("invalid palm scale")
    points /= palm_scale[:, None, None]

    if handedness == 0:
        points[:, :, 0] *= -1.0

    direction = points[:, MIDDLE_MCP, :2]
    angle = TARGET_ANGLE - np.arctan2(direction[:, 1], direction[:, 0])
    cosine = np.cos(angle)
    sine = np.sin(angle)
    x = points[:, :, 0].copy()
    y = points[:, :, 1].copy()
    points[:, :, 0] = x * cosine[:, None] - y * sine[:, None]
    points[:, :, 1] = x * sine[:, None] + y * cosine[:, None]
    if not np.all(np.isfinite(points)):
        raise ValueError("non-finite normalized features")
    return points.reshape(points.shape[0], -1).astype(np.float32)


@dataclass(frozen=True)
class BaselinePrediction:
    label: str
    distance: float
    second_label: str
    second_distance: float
    relative_margin: float
    distances: Dict[str, float]


class GestureCentroidClassifier:
    """Load centroid v1 or multi-prototype v2 experimental models."""

    def __init__(self, labels: Sequence[str], centroids: np.ndarray,
                 use_z: bool, feature_version: str = FEATURE_VERSION,
                 prototypes: np.ndarray = None,
                 prototype_labels: Sequence[str] = None,
                 neighbors_per_class: int = 3):
        self.labels = tuple(str(label) for label in labels)
        self.centroids = np.asarray(centroids, dtype=np.float32)
        self.use_z = bool(use_z)
        self.feature_version = str(feature_version)
        expected_dimensions = 63 if self.use_z else 42
        if not self.labels or self.centroids.shape != (
                len(self.labels), expected_dimensions):
            raise ValueError(
                f"invalid centroid shape {self.centroids.shape}; expected "
                f"({len(self.labels)},{expected_dimensions})")
        if self.feature_version != FEATURE_VERSION:
            raise ValueError(
                f"unsupported feature version: {self.feature_version}")
        if not np.all(np.isfinite(self.centroids)):
            raise ValueError("model centroids contain NaN/Inf")
        self.prototypes = (None if prototypes is None else
                           np.asarray(prototypes, dtype=np.float32))
        self.prototype_labels = (None if prototype_labels is None else
                                 tuple(str(label) for label in prototype_labels))
        self.neighbors_per_class = int(neighbors_per_class)
        if self.neighbors_per_class < 1:
            raise ValueError("neighbors_per_class must be positive")
        if self.prototypes is not None:
            if (self.prototype_labels is None or
                    self.prototypes.shape != (len(self.prototype_labels),
                                               expected_dimensions)):
                raise ValueError("prototype labels/shape mismatch")
            if not set(self.prototype_labels).issubset(set(self.labels)):
                raise ValueError("prototype contains unknown label")
            if not np.all(np.isfinite(self.prototypes)):
                raise ValueError("model prototypes contain NaN/Inf")

    @property
    def model_type(self) -> str:
        return "multi_prototype" if self.prototypes is not None else "nearest_centroid"

    @classmethod
    def load(cls, path: Path) -> "GestureCentroidClassifier":
        with np.load(Path(path), allow_pickle=False) as data:
            required = {"labels", "centroids", "feature_version", "use_z"}
            missing = required - set(data.files)
            if missing:
                raise ValueError(f"model missing keys: {sorted(missing)}")
            has_prototypes = {"prototypes", "prototype_labels"}.issubset(data.files)
            return cls(
                labels=data["labels"].tolist(),
                centroids=data["centroids"].copy(),
                use_z=bool(data["use_z"].item()),
                feature_version=str(data["feature_version"].item()),
                prototypes=(data["prototypes"].copy() if has_prototypes else None),
                prototype_labels=(data["prototype_labels"].tolist()
                                  if has_prototypes else None),
                neighbors_per_class=(int(data["neighbors_per_class"].item())
                                     if "neighbors_per_class" in data.files else 3),
            )

    def feature_distances(self, features: np.ndarray) -> np.ndarray:
        features = np.asarray(features, dtype=np.float32)
        if features.ndim == 1:
            features = features[None, :]
        if features.ndim != 2 or features.shape[1] != self.centroids.shape[1]:
            raise ValueError("invalid normalized feature shape")
        if self.prototypes is None:
            per_frame = np.sum(
                (features[:, None, :] - self.centroids[None, :, :]) ** 2,
                axis=2)
            return np.mean(per_frame, axis=0).astype(np.float32)

        prototype_distances = np.sum(
            (features[:, None, :] - self.prototypes[None, :, :]) ** 2,
            axis=2)
        class_distances = []
        prototype_labels = np.asarray(self.prototype_labels)
        for label in self.labels:
            values = prototype_distances[:, prototype_labels == label]
            if values.shape[1] == 0:
                raise ValueError(f"class has no prototypes: {label}")
            k = min(self.neighbors_per_class, values.shape[1])
            nearest = np.partition(values, k - 1, axis=1)[:, :k]
            class_distances.append(np.mean(nearest, axis=1))
        return np.mean(np.stack(class_distances, axis=1), axis=0).astype(np.float32)

    def distances(self, landmarks: np.ndarray, handedness: int) -> np.ndarray:
        array = np.asarray(landmarks)
        if array.shape == (21, 3):
            array = array[None, ...]
        return self.feature_distances(
            normalize_frames(array, handedness, self.use_z))

    def prediction_from_distances(self, distances: np.ndarray) -> BaselinePrediction:
        distances = np.asarray(distances, dtype=np.float64)
        if distances.shape != (len(self.labels),) or not np.all(np.isfinite(distances)):
            raise ValueError("invalid class distance vector")
        order = np.argsort(distances)
        best = int(order[0])
        second = int(order[1]) if len(order) > 1 else best
        best_distance = float(distances[best])
        second_distance = float(distances[second])
        relative_margin = ((second_distance - best_distance) /
                           max(abs(second_distance), 1e-8))
        return BaselinePrediction(
            label=self.labels[best],
            distance=best_distance,
            second_label=self.labels[second],
            second_distance=second_distance,
            relative_margin=float(np.clip(relative_margin, 0.0, 1.0)),
            distances={label: float(distance)
                       for label, distance in zip(self.labels, distances)},
        )

    def predict(self, landmarks: np.ndarray, handedness: int) -> BaselinePrediction:
        return self.prediction_from_distances(
            self.distances(landmarks, handedness))


class DistanceEma:
    """Small temporal smoother for per-frame class distances."""

    def __init__(self, alpha: float = 0.35):
        if not 0.0 < alpha <= 1.0:
            raise ValueError("alpha must be in (0,1]")
        self.alpha = float(alpha)
        self._values: Dict[object, np.ndarray] = {}

    def update(self, key, distances: np.ndarray) -> np.ndarray:
        current = np.asarray(distances, dtype=np.float32)
        previous = self._values.get(key)
        smoothed = (current if previous is None else
                    self.alpha * current + (1.0 - self.alpha) * previous)
        self._values[key] = smoothed
        return smoothed.copy()

    def retain(self, keys) -> None:
        keys = set(keys)
        self._values = {key: value for key, value in self._values.items()
                        if key in keys}

    def reset(self, key=None) -> None:
        if key is None:
            self._values.clear()
        else:
            self._values.pop(key, None)


class TemporalGestureGate:
    """Require several confident consecutive frames before changing output."""

    def __init__(self, min_margin: float = 0.15, dwell_frames: int = 3,
                 release_frames: int = 12):
        if not 0.0 <= min_margin <= 1.0:
            raise ValueError("min_margin must be in [0,1]")
        if dwell_frames < 1 or release_frames < 1:
            raise ValueError("frame thresholds must be positive")
        self.min_margin = float(min_margin)
        self.dwell_frames = int(dwell_frames)
        self.release_frames = int(release_frames)
        self._states = {}

    def update(self, key, prediction: BaselinePrediction) -> str:
        state = self._states.setdefault(key, {
            "candidate": None, "candidate_count": 0,
            "stable": None, "weak_count": 0,
        })
        if prediction.relative_margin < self.min_margin:
            state["candidate"] = None
            state["candidate_count"] = 0
            state["weak_count"] += 1
            if state["weak_count"] >= self.release_frames:
                state["stable"] = None
            return state["stable"] or "unknown"

        state["weak_count"] = 0
        if state["candidate"] == prediction.label:
            state["candidate_count"] += 1
        else:
            state["candidate"] = prediction.label
            state["candidate_count"] = 1
        if state["candidate_count"] >= self.dwell_frames:
            state["stable"] = prediction.label
        return state["stable"] or "unknown"

    def retain(self, keys) -> None:
        keys = set(keys)
        self._states = {key: value for key, value in self._states.items()
                        if key in keys}

    def reset(self, key=None) -> None:
        if key is None:
            self._states.clear()
        else:
            self._states.pop(key, None)
