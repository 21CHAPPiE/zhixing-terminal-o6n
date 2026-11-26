"""WebSocket hand-frame metadata; deliberately unaware of business objects."""

import time


def normalize_hand_landmarks(landmarks, frame_width: float, frame_height: float,
                             mirror_x: bool = False) -> list:
    """Serialize one 21-point hand to the browser's normalized coordinate space."""
    if landmarks is None:
        return []
    try:
        values = list(landmarks)
    except TypeError:
        return []
    if len(values) < 21:
        return []
    width = max(float(frame_width or 1), 1.0)
    height = max(float(frame_height or 1), 1.0)
    result = []
    for point in values[:21]:
        try:
            px = float(point[0]) / width
            py = float(point[1]) / height
            pz = float(point[2]) / width if len(point) > 2 else 0.0
        except (TypeError, ValueError, IndexError):
            return []
        result.append({
            "x": round(1.0 - px if mirror_x else px, 5),
            "y": round(py, 5),
            "z": round(pz, 5),
            "visibility": 1.0,
        })
    return result


def build_gesture_ws_payload(payload: dict, now_ms: int = None) -> dict:
    outgoing = dict(payload or {})
    preferred = outgoing.get("primary_hand", "right")
    if preferred not in ("left", "right"):
        preferred = "right"
    alternate = "left" if preferred == "right" else "right"
    primary = outgoing.get(preferred) or {}
    if not primary.get("is_active") and (outgoing.get(alternate) or {}).get("is_active"):
        preferred = alternate
        primary = outgoing.get(preferred) or {}

    raw_timestamp = primary.get("sample_time", outgoing.get("timestamp"))
    try:
        timestamp = float(raw_timestamp)
        if timestamp < 10_000_000_000:
            timestamp *= 1000
        timestamp = int(timestamp)
    except (TypeError, ValueError):
        timestamp = int(now_ms if now_ms is not None else time.time() * 1000)

    # Both existing pipelines own one persistent tracker slot per handedness;
    # use that slot only when the pipeline did not provide a richer track id.
    # This value identifies a hand track and is never a Cesium/business id.
    outgoing.update({
        "gesture_name": primary.get("gesture", outgoing.get("gesture", "无")),
        "confidence": float(primary.get("confidence", outgoing.get("confidence", 0.0)) or 0.0),
        "stable_track_id": primary.get(
            "stable_track_id", 1 if preferred == "right" else 0),
        "handedness": preferred,
        "screen_x": float(primary.get("x", outgoing.get("x", 0.5)) or 0.0),
        "screen_y": float(primary.get("y", outgoing.get("y", 0.5)) or 0.0),
        "timestamp": timestamp,
    })
    return outgoing
