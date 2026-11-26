#!/usr/bin/env python3
"""hand_landmark_lite calibration set from NATIVE MediaPipe ROI crops of a calibration video.

Shadow-only. Refuses (non-zero exit) unless the calibration source is disjoint from the
evaluation video: different file SHA256 and no decoded frame identical to any
evaluation frame. Requires at least --min-count crops; never pads or augments to reach it.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import mediapipe as mp
from mediapipe.framework import calculator_pb2
from mediapipe.python import packet_creator, packet_getter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phase14_build_calibration import check_disjoint

ROOT = Path(__file__).resolve().parents[1]
EVALUATION_VIDEO = ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'


def file_sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def frames(path):
    cap = cv2.VideoCapture(str(path))
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                return
            yield cv2.cvtColor(cv2.resize(bgr, (640, 480)), cv2.COLOR_BGR2RGB)
    finally:
        cap.release()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--calibration-video', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--min-count', type=int, default=300)
    ap.add_argument('--stride', type=int, default=1, help='use every Nth landmark crop')
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    evaluation = dict(video_sha256=file_sha(EVALUATION_VIDEO),
                      decoded_frame_sha256=[hashlib.sha256(f.tobytes()).hexdigest() for f in frames(EVALUATION_VIDEO)])
    source_sha = file_sha(args.calibration_video)
    original = mp.solutions.hands.Hands(static_image_mode=False, max_num_hands=2, model_complexity=0,
                                        min_detection_confidence=.6, min_tracking_confidence=.5)
    config = calculator_pb2.CalculatorGraphConfig(); config.ParseFromString(original._graph.binary_config); original.close()
    node = config.node.add(); node.name = 'phase14_debug_landmark'; node.calculator = 'TensorsToFloatsCalculator'
    node.input_stream.append('TENSORS:handlandmarkcpu__input_tensor'); node.output_stream.append('FLOATS:phase14_landmark')
    graph = mp.CalculatorGraph(graph_config=config)
    crops, meta, current = [], [], [0]
    def collect(_, packet):
        meta.append(dict(frame=current[0], timestamp=packet.timestamp.value))
        crops.append(np.asarray(packet_getter.get_float_list(packet), np.float32).reshape(224, 224, 3))
    graph.observe_output_stream('phase14_landmark', collect)
    graph.start_run({'model_complexity': packet_creator.create_int(0), 'num_hands': packet_creator.create_int(2),
                     'use_prev_landmarks': packet_creator.create_bool(True)})
    try:
        for i, rgb in enumerate(frames(args.calibration_video)):
            check_disjoint(source_sha, hashlib.sha256(rgb.tobytes()).hexdigest(), evaluation)
            current[0] = i
            graph.add_packet_to_input_stream('image', packet_creator.create_image_frame(
                rgb, image_format=mp.ImageFormat.SRGB).at((i+1)*33333))
            graph.wait_until_idle()
    finally:
        graph.close_all_packet_sources(); graph.wait_until_done()
    keep = list(range(0, len(crops), args.stride))
    if len(keep) < args.min_count:
        (out/'REFUSED.json').write_text(json.dumps(dict(reason='too few native ROI crops', found=len(keep),
                                                        required=args.min_count, source_sha256=source_sha), indent=1)+'\n')
        raise SystemExit('Only %d native crops (< %d); refusing to pad or augment' % (len(keep), args.min_count))
    data = np.stack([crops[k] for k in keep])
    if not np.isfinite(data).all() or data.min() < 0 or data.max() > 1:
        raise ValueError('Native landmark tensor outside the graph 0..1 contract')
    np.save(out/'calibration_nhwc_01.npy', data)
    (out/'manifest.json').write_text(json.dumps(dict(
        source_video=str(args.calibration_video), source_sha256=source_sha,
        evaluation_video_sha256=evaluation['video_sha256'], evaluation_frames_checked=len(evaluation['decoded_frame_sha256']),
        disjoint_checks=['file sha256 differs', 'no decoded calibration frame equals an evaluation frame'],
        count=int(len(data)), layout='NHWC 1x224x224x3 RGB float 0..1 (native ImageToTensor output)',
        crops=[meta[k] for k in keep], npy_sha256=file_sha(out/'calibration_nhwc_01.npy'), shadow_only=True), indent=1)+'\n')
    print('calibration crops', len(data))


if __name__ == '__main__':
    main()
