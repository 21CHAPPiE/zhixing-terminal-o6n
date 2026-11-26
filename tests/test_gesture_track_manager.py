from dataclasses import replace

import numpy as np

from src.gesture_dataset.schema import DEFAULT_CONFIG, DetectedHand
from src.gesture_dataset.track_manager import TrackManager


def detection(x, handedness=1, frame_id=0):
    lm = np.zeros((21, 3), dtype=np.float32)
    lm[:, 0] = x
    lm[:, 1] = 200
    return DetectedHand(
        landmarks=lm, scores=np.full(21, 0.95, dtype=np.float32),
        bbox=(x - 40, 150, x + 40, 250), wrist=(x, 220), cx=x, cy=200,
        detected_handedness=handedness, handedness_confidence=0.9,
        frame_id=frame_id, timestamp_monotonic=frame_id / 30,
    )


def test_single_track_survives_handedness_flip_and_short_loss():
    cfg = replace(DEFAULT_CONFIG, track_max_lost=3)
    manager = TrackManager(cfg, frame_w=1000, frame_h=600)
    first = manager.update([detection(200, 0, 1)])[0]
    assert manager.update([]) == []
    assert manager.update([]) == []
    recovered = manager.update([detection(215, 1, 4)])[0]
    assert recovered.stable_track_id == first.stable_track_id
    assert recovered.detected_handedness == 1


def test_track_expires_only_after_max_lost_frames():
    manager = TrackManager(replace(DEFAULT_CONFIG, track_max_lost=3), 1000, 600)
    old = manager.update([detection(200)])[0].stable_track_id
    for _ in range(3):
        manager.update([])
        assert old in manager.get_all_track_ids()
    manager.update([])
    assert old not in manager.get_all_track_ids()
    assert manager.update([detection(200)])[0].stable_track_id != old


def test_two_hands_keep_geometry_identity_when_handedness_swaps():
    manager = TrackManager(DEFAULT_CONFIG, 1000, 600)
    initial = manager.update([detection(200, 0), detection(800, 1)])
    ids = {round(hand.cx): hand.stable_track_id for hand in initial}
    later = manager.update([detection(230, 1), detection(770, 0)])
    assert {round(hand.cx): hand.stable_track_id for hand in later} == {
        230: ids[200], 770: ids[800],
    }


def test_close_symmetric_hands_are_marked_ambiguous():
    cfg = replace(DEFAULT_CONFIG, track_ambiguous_threshold=0.20)
    manager = TrackManager(cfg, 1000, 600)
    manager.update([detection(430, 0), detection(570, 1)])
    close = manager.update([detection(495, 1), detection(505, 0)])
    assert all(hand.ambiguous for hand in close)


def test_one_detection_can_match_second_of_two_tracks_and_manager_caps_at_two():
    manager = TrackManager(DEFAULT_CONFIG, 1000, 600)
    initial = manager.update([detection(200), detection(800), detection(950)])
    assert len(initial) == 2
    right_id = initial[1].stable_track_id
    only_right = manager.update([detection(790)])[0]
    assert only_right.stable_track_id == right_id
    assert len(manager.get_all_track_ids()) <= 2


def test_velocity_prediction_preserves_identity_through_crossing():
    manager = TrackManager(DEFAULT_CONFIG, 1000, 600)
    initial = manager.update([detection(300, 0), detection(700, 1)])
    left_id, right_id = initial[0].stable_track_id, initial[1].stable_track_id
    manager.update([detection(450, 1), detection(550, 0)])
    crossed = manager.update([detection(550, 0), detection(450, 1)])
    by_x = {round(hand.cx): hand.stable_track_id for hand in crossed}
    assert by_x == {550: left_id, 450: right_id}
