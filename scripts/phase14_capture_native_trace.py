#!/usr/bin/env python3
"""Record every native MediaPipe ROI/tracking stream per frame; shadow-only, file output only.

Observes existing streams of the production-equivalent hands graph (no production
graph file is changed, nothing is published). Used by phase14_t1_segment_gates.py.
"""
import argparse
import json
from pathlib import Path

import cv2
import mediapipe as mp
from mediapipe.framework import calculator_pb2
from mediapipe.python import packet_creator, packet_getter

ROOT = Path(__file__).resolve().parents[1]
RECT_STREAMS = ['hand_rects_from_palm_detections', 'gated_prev_hand_rects_from_landmarks',
                'hand_rects', 'hand_rects_from_landmarks']


def rect(r):
    return dict(x=r.x_center, y=r.y_center, w=r.width, h=r.height, rotation=r.rotation)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', required=True)
    ap.add_argument('--frames', type=int, default=325)
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    original = mp.solutions.hands.Hands(static_image_mode=False, max_num_hands=2, model_complexity=0,
                                        min_detection_confidence=.6, min_tracking_confidence=.5)
    config = calculator_pb2.CalculatorGraphConfig(); config.ParseFromString(original._graph.binary_config); original.close()
    (out/'graph.pbtxt').write_text(str(config))
    graph = mp.CalculatorGraph(graph_config=config)
    frames = [dict(frame=i) for i in range(args.frames)]; current = [0]

    def keep(name, convert):
        def callback(_, packet):
            frames[current[0]].setdefault(name, []).append(convert(packet))
        graph.observe_output_stream(name, callback)
    for name in RECT_STREAMS:
        keep(name, lambda p: [rect(r) for r in packet_getter.get_proto_list(p)])
    keep('palm_detections', lambda p: [dict(
        score=list(d.score), box=[d.location_data.relative_bounding_box.xmin, d.location_data.relative_bounding_box.ymin,
                                  d.location_data.relative_bounding_box.width, d.location_data.relative_bounding_box.height],
        keypoints=[[k.x, k.y] for k in d.location_data.relative_keypoints]) for d in packet_getter.get_proto_list(p)])
    keep('multi_hand_landmarks', lambda p: [[[v.x, v.y, v.z] for v in lm.landmark] for lm in packet_getter.get_proto_list(p)])
    keep('multi_handedness', lambda p: [[dict(label=c.label, score=c.score) for c in cl.classification]
                                        for cl in packet_getter.get_proto_list(p)])
    keep('handlandmarkcpu__hand_presence_score', packet_getter.get_float)
    # Palm gate output: a packet means the palm model ran, even if it found nothing
    # (empty results emit no palm_detections packet).
    keep('palm_detection_image', lambda p: p.timestamp.value)
    graph.start_run({'model_complexity': packet_creator.create_int(0), 'num_hands': packet_creator.create_int(2),
                     'use_prev_landmarks': packet_creator.create_bool(True)})
    source = ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'
    cap = cv2.VideoCapture(str(source))
    try:
        for i in range(args.frames):
            current[0] = i; ok, bgr = cap.read()
            if not ok:
                raise RuntimeError('Decode failed at frame %d' % i)
            rgb = cv2.cvtColor(cv2.resize(bgr, (640, 480)), cv2.COLOR_BGR2RGB)
            graph.add_packet_to_input_stream('image', packet_creator.create_image_frame(
                rgb, image_format=mp.ImageFormat.SRGB).at((i+1)*33333))
            graph.wait_until_idle()
    finally:
        cap.release(); graph.close_all_packet_sources(); graph.wait_until_done()
    for f in frames:
        # One packet per stream per frame is the expected contract; flatten and verify.
        for name in RECT_STREAMS+['palm_detections', 'multi_hand_landmarks', 'multi_handedness']:
            values = f.get(name, [])
            if len(values) > 1:
                raise ValueError('More than one packet per frame on '+name)
            f[name] = values[0] if values else None
        if len(f.get('palm_detection_image', [])) > 1:
            raise ValueError('More than one palm gate packet per frame')
        f['palm_ran'] = bool(f.pop('palm_detection_image', []))
    result = dict(source_video=str(source), image_size=[640, 480], frames=frames, mediapipe=mp.__version__,
                  shadow_only=True, production_graph_changed=False,
                  note='None = no packet that frame (e.g. palm gated off); [] = empty vector packet')
    (out/'trace.json').write_text(json.dumps(result)+'\n')
    print(dict(frames=len(frames), palm_frames=sum(f['palm_ran'] for f in frames)))


if __name__ == '__main__':
    main()
