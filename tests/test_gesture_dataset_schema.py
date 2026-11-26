from dataclasses import replace

import numpy as np

from src.gesture_dataset.schema import (
    DEFAULT_CONFIG,
    LABELS,
    NPZ_KEYS,
    DetectedHand,
)
import pytest

try:
    from tools.gesture_dataset_collector import build_parser, collector_config
except ImportError:  # the gesture data-collection tool is not part of this repository
    build_parser = collector_config = None


def test_static_label_contract_and_defaults():
    assert LABELS == {
        0: "none", 1: "open_palm", 2: "fist", 3: "pinch",
        4: "ok", 5: "victory", 6: "thumb_up", 7: "index_curl",
    }
    assert DEFAULT_CONFIG.writer_queue_max <= 4
    assert DEFAULT_CONFIG.save_preview_video is False
    assert DEFAULT_CONFIG.save_raw_images is False
    assert DEFAULT_CONFIG.max_lost_frames == 3
    assert set(NPZ_KEYS) == {
        "landmarks", "scores", "bbox", "wrist", "frame_id",
        "timestamp_monotonic", "detected_handedness",
        "handedness_confidence", "ambiguous", "valid",
    }
    assert replace(DEFAULT_CONFIG, sample_hz=20).sample_hz == 20


def test_detected_hand_keeps_raw_handedness_and_coordinates():
    landmarks = np.arange(63, dtype=np.float32).reshape(21, 3)
    hand = DetectedHand(
        landmarks=landmarks,
        scores=np.ones(21, dtype=np.float32),
        bbox=(1, 2, 30, 40), wrist=(3.0, 4.0), cx=15.5, cy=21.0,
        detected_handedness=0, handedness_confidence=0.9,
    )
    assert hand.detected_handedness == 0
    np.testing.assert_array_equal(hand.landmarks, landmarks)


@pytest.mark.skipif(build_parser is None,
                    reason="需要手势数据采集工具 tools/gesture_dataset_collector，该工具不在本仓库中")
def test_collector_cli_defaults_and_overrides_without_loading_hardware():
    args = build_parser().parse_args(["--person-id", "p01", "--session-id", "s01"])
    config = collector_config(args)
    assert args.pipeline == "gold"
    assert config.save_preview_video is False
    assert config.clip_seconds == 1.5

    args = build_parser().parse_args([
        "--person-id", "p01", "--session-id", "s01",
        "--max-lost-frames", "5", "--sample-hz", "20",
    ])
    config = collector_config(args)
    assert config.max_lost_frames == config.track_max_lost == 5
    assert config.sample_hz == 20
