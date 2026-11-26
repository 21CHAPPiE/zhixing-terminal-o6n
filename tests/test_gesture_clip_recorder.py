from dataclasses import replace

import numpy as np

from src.gesture_dataset.clip_recorder import ClipRecorder
from src.gesture_dataset.schema import DEFAULT_CONFIG, MODE_BOTH_SAME, TrackedHand


def tracked(track_id, frame_id, *, ambiguous=False, valid=True, handedness=1):
    lm = np.zeros((21, 3), dtype=np.float32)
    lm[:, 0] = 100 + track_id * 200
    lm[:, 1] = 200
    return TrackedHand(
        stable_track_id=track_id, detected_handedness=handedness,
        handedness_confidence=0.9, handedness_source="model_handedness",
        landmarks=lm, scores=np.full(21, 0.9, dtype=np.float32),
        bbox=(80 + track_id * 200, 150, 180 + track_id * 200, 260),
        wrist=(100 + track_id * 200, 220), cx=130 + track_id * 200, cy=205,
        lost_count=0, ambiguous=ambiguous, valid=valid, frame_id=frame_id,
        timestamp_monotonic=frame_id / 10,
    )


def configured_recorder(mode="single", min_frames=3, max_ambiguous=0.2):
    cfg = replace(
        DEFAULT_CONFIG, countdown_seconds=0, clip_seconds=0.4, sample_hz=10,
        min_valid_frames=min_frames, min_valid_frame_ratio=0.75,
        max_ambiguous_ratio=max_ambiguous, max_lost_frames=1,
    )
    recorder = ClipRecorder(cfg)
    recorder.person_id = "p01"
    recorder.session_id = "s01"
    recorder.source_pipeline = "gold"
    recorder.set_label(1)
    recorder.set_mode(mode)
    recorder.set_target_track(7)
    recorder.start_countdown(now=10.0)
    return recorder


def finish(recorder, frames_by_time):
    result = None
    for now, hands in frames_by_time:
        current = recorder.on_frame(hands, now=now)
        if current is not None:
            result = current
    return result


def test_single_records_only_locked_target():
    recorder = configured_recorder()
    rows = []
    for i, now in enumerate((10.11, 10.22, 10.33, 10.44), 1):
        rows.append((now, [tracked(8, i), tracked(7, i)]))
    result = finish(recorder, rows)[0]
    assert result["metadata"].status == "saved"
    assert result["metadata"].stable_track_id == 7
    assert result["arrays"]["landmarks"].shape == (4, 21, 3)


def test_insufficient_frames_and_excessive_ambiguity_are_rejected():
    few = configured_recorder(min_frames=4)
    result = finish(few, [(10.11, [tracked(7, 1)]), (10.44, [tracked(7, 2)])])[0]
    assert result["metadata"].status == "rejected"
    assert "insufficient_valid_frames" in result["metadata"].rejection_reason

    ambiguous = configured_recorder(max_ambiguous=0.2)
    result = finish(ambiguous, [
        (10.11, [tracked(7, 1, ambiguous=True)]),
        (10.22, [tracked(7, 2)]),
        (10.33, [tracked(7, 3)]),
        (10.44, [tracked(7, 4)]),
    ])[0]
    assert result["metadata"].status == "rejected"
    assert "high_ambiguous_ratio" in result["metadata"].rejection_reason


def test_single_rejects_target_loss_beyond_limit_without_switching():
    recorder = configured_recorder(min_frames=1)
    result = finish(recorder, [
        (10.11, [tracked(7, 1)]),
        (10.22, [tracked(8, 2)]),
        (10.33, [tracked(8, 3)]),
        (10.44, [tracked(7, 4)]),
    ])[0]
    assert result["metadata"].stable_track_id == 7
    assert result["metadata"].status == "rejected"
    assert "target_lost" in result["metadata"].rejection_reason


def test_both_same_is_atomic_and_shares_group_and_clip_ids():
    recorder = configured_recorder(MODE_BOTH_SAME, min_frames=3)
    result = finish(recorder, [
        (10.11, [tracked(7, 1, handedness=0), tracked(8, 1)]),
        (10.22, [tracked(7, 2, handedness=0), tracked(8, 2)]),
        (10.33, [tracked(7, 3, handedness=0), tracked(8, 3)]),
        (10.44, [tracked(7, 4, handedness=0), tracked(8, 4)]),
    ])
    assert len(result) == 2
    a, b = [item["metadata"] for item in result]
    assert a.status == b.status == "saved"
    assert a.sample_id != b.sample_id
    assert a.group_id == b.group_id
    assert a.clip_id == b.clip_id
    assert a.stable_track_id != b.stable_track_id

    broken = configured_recorder(MODE_BOTH_SAME, min_frames=3)
    result = finish(broken, [
        (10.11, [tracked(7, 1), tracked(8, 1)]),
        (10.22, [tracked(7, 2)]),
        (10.33, [tracked(7, 3)]),
        (10.44, [tracked(7, 4)]),
    ])
    assert all(item["metadata"].status == "rejected" for item in result)

