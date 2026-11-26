"""Experimental CIX 21-point hand ROI adapter. No detector or handedness model.

The caller must supply a valid ROI and user-handedness from an existing tracker.
Outputs are for shadow evaluation, never automatically sent to TaskManager.
"""
from dataclasses import dataclass
import numpy as np


@dataclass
class HandObservation:
    landmarks: np.ndarray
    handness: int
    roi: tuple
    backend: str
    mock: bool
    depth_source: str = 'unavailable-zero-padding'
    source_pipeline: str = 'cix-handpose-experimental'


def prepare_roi(frame, roi):
    import cv2
    frame = np.asarray(frame)
    if frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
        raise ValueError('Expected uint8 BGR frame [H,W,3]')
    if len(roi) != 4 or not np.isfinite(roi).all():
        raise ValueError('Invalid ROI')
    h, w = frame.shape[:2]
    x1, y1 = np.maximum(np.floor(roi[:2]), 0).astype(int)
    x2, y2 = np.minimum(np.ceil(roi[2:]), (w, h)).astype(int)
    if x2 <= x1 or y2 <= y1:
        raise ValueError('Empty/outside ROI')
    crop = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2RGB)
    resized = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LINEAR)
    tensor = np.ascontiguousarray(resized.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0
    return tensor, (int(x1), int(y1), int(x2), int(y2))


def decode_landmarks(output, roi):
    points = np.asarray(output, dtype=np.float32)
    if points.size != 42 or not np.isfinite(points).all():
        raise ValueError('Expected 42 finite values (21 hand points), never a human-pose tensor')
    x1, y1, x2, y2 = roi
    if x2 <= x1 or y2 <= y1:
        raise ValueError('Invalid ROI bounds')
    xy = points.reshape(21, 2) * (x2 - x1, y2 - y1) + (x1, y1)
    # Original RBF-SVM uses XY only. These zeros are NOT measured depth.
    return np.column_stack((xy, np.zeros(21))).astype(np.float32)


class CixHandPose:
    def __init__(self, engine):
        self.engine = engine

    def infer(self, frame, roi, handness):
        if isinstance(handness, bool) or handness not in (0, 1):
            raise ValueError('handness must come from caller: 0=user left, 1=user right')
        tensor, bounds = prepare_roi(frame, roi)
        outputs = self.engine.forward([tensor])
        if len(outputs) != 1:
            raise ValueError('Expected exactly one handpose output tensor')
        return HandObservation(decode_landmarks(outputs[0], bounds), handness, bounds,
                               self.engine.backend, self.engine.mock)
