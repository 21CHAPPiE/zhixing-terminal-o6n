"""Shared learned-gesture runtime for MediaPipe and Rock5A RTMPose."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

from .baseline_classifier import BaselinePrediction, DistanceEma, TemporalGestureGate
from .svm_classifier import SVM_MODEL_TYPE, load_gesture_model


SRC_ROOT = Path(__file__).resolve().parents[1]
ACTIVE_MODEL_PATH = SRC_ROOT / "dataset" / "models" / "gesture_current.npz"
VERSIONED_FALLBACK_MODEL = (
    SRC_ROOT / "dataset" / "svm_129_clips_v3" /
    "gesture_rbf_svm_v3.npz"
)

LEARNED_GESTURE_MAP = {
    "none": "无",
    "open_palm": "张开手掌",
    "fist": "握拳",
    "pinch": "捏合",
    "ok": "OK",
    "victory": "胜利",
    "thumb_up": "大拇指朝上",
    "index_curl": "食指弯曲",
}


def learned_label_to_gesture(label: str) -> str:
    return LEARNED_GESTURE_MAP.get(str(label), "无")


def resolve_learned_model_path(explicit: Optional[str] = None) -> Path:
    """Resolve an explicit/env/active model while keeping the v3 fallback."""
    if explicit:
        return Path(explicit).expanduser().resolve()
    configured = (os.getenv("GESTURE_MODEL_PATH") or
                  os.getenv("GESTURE_MEDIAPIPE_MODEL"))
    if configured:
        return Path(configured).expanduser().resolve()
    if ACTIVE_MODEL_PATH.is_file():
        return ACTIVE_MODEL_PATH.resolve()
    return VERSIONED_FALLBACK_MODEL.resolve()


def prepare_landmarks(landmarks: np.ndarray) -> np.ndarray:
    """Normalize MediaPipe [21,3] and RTMPose [21,2] to the model API."""
    values = np.asarray(landmarks, dtype=np.float32)
    single = values.ndim == 2
    if single:
        values = values[None, ...]
    if values.ndim != 3 or values.shape[1] != 21 or values.shape[2] not in (2, 3):
        raise ValueError(f"expected [T,21,2|3], got {values.shape}")
    if values.shape[2] == 2:
        values = np.concatenate(
            [values, np.zeros((*values.shape[:2], 1), dtype=np.float32)],
            axis=2)
    return values[0] if single else values


def prediction_quality(prediction: BaselinePrediction,
                       model_type: str = SVM_MODEL_TYPE) -> float:
    """Turn the learned margin/OOD measurement into a bounded quality score."""
    margin_quality = 0.65 + 0.35 * prediction.relative_margin
    if model_type == SVM_MODEL_TYPE:
        distance_quality = np.clip(1.0 - 0.25 * prediction.distance, 0.5, 1.0)
    else:
        # Legacy centroid distances are not normalized OOD ratios.
        distance_quality = 1.0
    return float(np.clip(margin_quality * distance_quality, 0.0, 1.0))


@dataclass(frozen=True)
class LearnedGestureResult:
    gesture: str
    stable_label: str
    raw_label: str
    prediction: BaselinePrediction
    fast_switch: bool


class LearnedGestureRuntime:
    """Responsive temporal wrapper shared by both keypoint backends.

    A strong change clears stale EMA/gate state immediately.  Normal static
    gestures then require two consistent frames.  System gestures receive the
    longer existing safety dwell in each production pipeline after this layer.
    """

    def __init__(self, classifier, source_pipeline: str,
                 ema_alpha: float = 0.55, min_margin: float = 0.15,
                 dwell_frames: int = 2,
                 release_frames: int = 6, fast_switch_margin: float = 0.30,
                 fast_switch_max_ood: float = 1.0):
        if source_pipeline not in ("mediapipe", "gold"):
            raise ValueError(f"unsupported source pipeline: {source_pipeline}")
        self.classifier = classifier
        self.source_pipeline = source_pipeline
        self.smoother = DistanceEma(alpha=ema_alpha)
        self.gate = TemporalGestureGate(
            min_margin=min_margin,
            dwell_frames=dwell_frames,
            release_frames=release_frames,
        )
        self.fast_switch_margin = float(fast_switch_margin)
        self.fast_switch_max_ood = float(fast_switch_max_ood)
        self._stable_labels = {}

    @property
    def model_type(self) -> str:
        return self.classifier.model_type

    @property
    def labels(self):
        return self.classifier.labels

    @classmethod
    def load(cls, model_path: Path, source_pipeline: str, **kwargs):
        classifier = load_gesture_model(Path(model_path))
        compatible = getattr(
            classifier, "compatible_sources", ("mediapipe", "gold"))
        if source_pipeline not in compatible:
            raise ValueError(
                f"model does not support {source_pipeline}; supports {compatible}")
        return cls(classifier, source_pipeline, **kwargs)

    def _measurements(self, landmarks: np.ndarray, handedness: int):
        prepared = prepare_landmarks(landmarks)
        return self.classifier.distances(prepared, handedness)

    def update(self, handedness: int,
               landmarks: np.ndarray) -> LearnedGestureResult:
        measurements = self._measurements(landmarks, handedness)
        raw_prediction = self.classifier.prediction_from_distances(measurements)
        previous_stable = self._stable_labels.get(handedness)
        ood_ok = (self.model_type != SVM_MODEL_TYPE or
                  raw_prediction.distance <= self.fast_switch_max_ood)
        fast_switch = bool(
            previous_stable is not None and
            raw_prediction.label != previous_stable and
            raw_prediction.relative_margin >= self.fast_switch_margin and
            ood_ok
        )
        if fast_switch:
            # Do not let the previous gesture's EMA delay a clear new pose.
            self.smoother.reset(handedness)
            self.gate.reset(handedness)
            self._stable_labels.pop(handedness, None)

        smoothed = self.smoother.update(handedness, measurements)
        prediction = self.classifier.prediction_from_distances(smoothed)
        stable_label = self.gate.update(handedness, prediction)
        if stable_label != "unknown":
            self._stable_labels[handedness] = stable_label
        return LearnedGestureResult(
            gesture=("无" if stable_label == "unknown" else
                     learned_label_to_gesture(stable_label)),
            stable_label=stable_label,
            raw_label=raw_prediction.label,
            prediction=prediction,
            fast_switch=fast_switch,
        )

    def reset(self, handedness: Optional[int] = None):
        self.smoother.reset(handedness)
        self.gate.reset(handedness)
        if handedness is None:
            self._stable_labels.clear()
        else:
            self._stable_labels.pop(handedness, None)

    def retain(self, handedness_values):
        keys = set(handedness_values)
        self.smoother.retain(keys)
        self.gate.retain(keys)
        self._stable_labels = {
            key: value for key, value in self._stable_labels.items()
            if key in keys
        }
