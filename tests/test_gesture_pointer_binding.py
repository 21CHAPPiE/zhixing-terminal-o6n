"""真实手势坐标到业务 pointer target 的后端边界测试。"""

import os
import sys
import time

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(PROJECT_DIR, "src"))

from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.fusion import MultimodalFusionEngine
from src.assistant_runtime.runtime_container import RuntimeContainer
from gesture_ws_payload import build_gesture_ws_payload, normalize_hand_landmarks


def pointer_payload(object_id, confidence=0.9):
    return {
        "objectId": object_id,
        "objectType": "reservoir" if object_id else "",
        "displayName": f"水库-{object_id}" if object_id else "",
        "confidence": confidence,
        "screenX": 640,
        "screenY": 360,
        "timestamp": int(time.time() * 1000),
    }


def test_rock5a_transport_keeps_real_hand_fields_without_business_id():
    result = build_gesture_ws_payload({
        "primary_hand": "right",
        "right": {
            "gesture": "张开手掌",
            "confidence": 0.91,
            "stable_track_id": 27,
            "x": 0.31,
            "y": 0.42,
            "is_active": True,
            "sample_time": 1_800_000_000.125,
        },
    })

    assert result["gesture_name"] == "张开手掌"
    assert result["confidence"] == 0.91
    assert result["stable_track_id"] == 27
    assert result["handedness"] == "right"
    assert result["screen_x"] == 0.31
    assert result["screen_y"] == 0.42
    assert result["timestamp"] == 1_800_000_000_125
    assert "objectId" not in result


def test_21_landmarks_are_normalized_for_browser_preview():
    raw = [[index * 10, index * 5, -index] for index in range(21)]
    result = normalize_hand_landmarks(raw, frame_width=400, frame_height=200, mirror_x=True)

    assert len(result) == 21
    assert result[0] == {"x": 1.0, "y": 0.0, "z": 0.0, "visibility": 1.0}
    assert result[20]["x"] == 0.5
    assert result[20]["y"] == 0.5


def test_raw_screen_coordinates_cannot_become_a_business_target():
    container = RuntimeContainer(enabled=True)
    container.start()
    container.on_gesture_data({
        "right": {"gesture": "张开手掌", "x": 0.31, "y": 0.42,
                  "confidence": 0.95, "is_active": True},
        "combined": "none",
    })

    pointer = container.context_store.get_pointer("default")
    assert pointer.object_id == ""
    result = container.fusion_engine.fuse("default", "这里")
    assert result.success is False
    assert result.error_code == "FUSION_NO_TARGET"
    container.stop()


def test_formal_pointer_update_enters_session_scoped_context_store():
    container = RuntimeContainer(enabled=True)
    container.start()
    container.handle_new_protocol_message({
        "type": "pointer.update",
        "sessionId": "session-a",
        "payload": pointer_payload("live-reservoir-a"),
    }, client_id="business-dashboard")

    pointer = container.context_store.get_pointer("business-dashboard", "session-a")
    assert pointer.object_id == "live-reservoir-a"
    assert container.context_store.get_pointer("business-dashboard", "session-b") is None
    container.stop()


def test_pointer_targets_are_isolated_by_client_and_session():
    store = ContextStore()
    store.update_pointer("client-a", pointer_payload("reservoir-a1"), "session-1")
    store.update_pointer("client-a", pointer_payload("reservoir-a2"), "session-2")
    store.update_pointer("client-b", pointer_payload("reservoir-b1"), "session-1")

    assert store.get_pointer("client-a", "session-1").object_id == "reservoir-a1"
    assert store.get_pointer("client-a", "session-2").object_id == "reservoir-a2"
    assert store.get_pointer("client-b", "session-1").object_id == "reservoir-b1"


def test_low_confidence_pointer_is_not_usable():
    store = ContextStore()
    store.update_pointer("client", pointer_payload("low-confidence", 0.49), "session")
    result = MultimodalFusionEngine(store).fuse("client", "这里", "session")
    assert result.success is False
    assert result.error_code == "FUSION_NO_TARGET"


def test_expired_pointer_is_not_usable():
    store = ContextStore()
    store.update_pointer("client", pointer_payload("expired"), "session")
    store.get_context("client", "session").last_pointer_time = time.time() - 2
    result = MultimodalFusionEngine(store, fusion_window_ms=1500).fuse(
        "client", "这里", "session")
    assert result.success is False
    assert result.error_code == "FUSION_WINDOW_EXPIRED"


def test_clear_pointer_invalidates_previous_target():
    store = ContextStore()
    store.update_pointer("client", pointer_payload("live"), "session")
    store.update_pointer("client", pointer_payload("", 0), "session")
    result = MultimodalFusionEngine(store).fuse("client", "这里", "session")
    assert result.success is False
    assert result.error_code == "FUSION_NO_TARGET"
