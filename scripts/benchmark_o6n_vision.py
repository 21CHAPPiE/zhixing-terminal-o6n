#!/usr/bin/env python3
"""Reproducible file-only CIX vision benchmarks; no camera, WS or business actions.

prepare-video runs in the existing MediaPipe environment. Other modes run in
the isolated vision environment. Recorded ROI comes from CPU MediaPipe, not NPU.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import resource
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
OUT = ROOT / '.cache/vision-npu'
# Official CIX Model Hub checkout: --hub or env CIX_MODEL_HUB (empty by default; only mode=model needs it).
HUB = Path(os.environ['CIX_MODEL_HUB']) if os.environ.get('CIX_MODEL_HUB') else None


def summary(values):
    import numpy as np
    return dict(n=len(values), p50=float(np.percentile(values, 50)),
                p95=float(np.percentile(values, 95)), mean=float(np.mean(values))) if len(values) else None


def resources(start, cpu):
    wall = time.perf_counter() - start
    return dict(wall_s=wall, process_cpu_percent=(time.process_time() - cpu) / wall * 100,
                peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


def make_engine(name, backend):
    from vision_npu.noe import NoeEngine
    model_dir = ROOT / '.tools/vision-npu/models' / name
    if backend == 'npu':
        return NoeEngine(next(model_dir.glob('*.cix')))
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.enable_profiling = True
    options.profile_file_prefix = str(OUT / f'ort-{name}')
    start = time.perf_counter()
    session = ort.InferenceSession(str(next(model_dir.glob('*.onnx'))),
                                  options, providers=['CPUExecutionProvider'])

    class CPU:
        mock = False
        backend = 'CPUExecutionProvider'
        load_ms = (time.perf_counter() - start) * 1000
        tensor_metadata = dict(inputs=[dict(name=x.name, shape=x.shape, type=x.type) for x in session.get_inputs()],
                               outputs=[dict(name=x.name, shape=x.shape, type=x.type) for x in session.get_outputs()])

        def forward(self, values):
            return session.run(None, {x.name: value for x, value in zip(session.get_inputs(), values)})

        def close(self):
            self.profile_path = session.end_profiling()

    return CPU()


def label(classifier, points, handness):
    p = classifier.predict(points, handness)
    return dict(raw_label=p.label, ood=p.distance, margin=p.relative_margin,
                accepted_label=p.label if p.relative_margin >= 0.15 and p.distance <= 1.0 else 'none')


def prepare_video(args):
    if args.mode == 'hybrid':
        with make_engine('handpose', 'npu') as engine:
            return _prepare_video(args, engine)
    return _prepare_video(args)


def _prepare_video(args, engine=None):
    import cv2
    import numpy as np
    from gesture_pipeline_mediapipe import MediaPipeHandTracker
    from gesture_dataset.learned_runtime import resolve_learned_model_path
    from gesture_dataset.svm_classifier import load_gesture_model
    classifier = load_gesture_model(resolve_learned_model_path())
    hybrid = args.mode == 'hybrid'
    adapter = None
    evidence = {}
    if hybrid:
        from vision_npu.handpose import CixHandPose
        from vision_npu.noe import process_evidence
        adapter = CixHandPose(engine)
        evidence = process_evidence()
    runs = []
    for repeat in range(args.repeats):
        start = time.perf_counter()
        tracker = MediaPipeHandTracker(max_hands=2, input_mirrored=False)
        load_ms = (time.perf_counter() - start) * 1000
        cap = cv2.VideoCapture(str(args.video))
        if not cap.isOpened():
            raise RuntimeError('Cannot decode video')
        fps = cap.get(cv2.CAP_PROP_FPS)
        rows = []
        start, cpu = time.perf_counter(), time.process_time()
        try:
            while len(rows) < args.max_frames:
                frame_start = time.perf_counter()
                ok, frame = cap.read()
                if not ok:
                    break
                frame_shape = list(frame.shape)
                infer_start = time.perf_counter()
                hands = tracker.update(frame)
                infer_ms = (time.perf_counter() - infer_start) * 1000
                values = []
                for hand in hands:
                    if not hand.useful:
                        continue
                    points = hand.lm
                    roi = [hand.x1, hand.y1, hand.x2, hand.y2]
                    npu_ms = None
                    if hybrid:
                        hand_start = time.perf_counter()
                        points = adapter.infer(frame, roi, hand.handness).landmarks
                        npu_ms = (time.perf_counter() - hand_start) * 1000
                    values.append(dict(handness=hand.handness, roi=[hand.x1, hand.y1, hand.x2, hand.y2],
                                       points=points.tolist(), cpu_points=hand.lm.tolist() if hybrid else None,
                                       npu_hand_ms=npu_ms,
                                       prediction=label(classifier, points, hand.handness)))
                rows.append(dict(frame=len(rows), mediapipe_ms=infer_ms,
                                 frame_ms=(time.perf_counter() - frame_start) * 1000, hands=values))
        finally:
            cap.release()
            tracker.hands.close()
        run = dict(repeat=repeat, load_ms=load_ms, fps_source=fps, frames=rows,
                   mediapipe_ms=summary([x['mediapipe_ms'] for x in rows]),
                   frame_ms=summary([x['frame_ms'] for x in rows]), **resources(start, cpu))
        run['throughput_fps'] = len(rows) / run['wall_s']
        runs.append(run)
        print('Hybrid shadow run' if hybrid else 'CPU tracker run', repeat, run['mediapipe_ms'], flush=True)
    with args.video.open('rb') as f:
        sha = hashlib.file_digest(f, 'sha256').hexdigest()
    result = dict(video=str(args.video), sha256=sha, repeats=args.repeats,
                  source='MediaPipe legacy solutions lite, TFLite XNNPACK CPU',
                  frame_shape=frame_shape, runs=runs, mock=False, **evidence,
                  note='No independent human landmark/class truth; same original video, unpaced throughput')
    if hybrid:
        result['source'] = 'CPU MediaPipe ROI/handedness + libnoe NPU handpose + original CPU RBF-SVM; shadow only'
    (OUT / ('hybrid-video.json' if hybrid else 'mediapipe-video.json')).write_text(json.dumps(result, indent=2))


def model_benchmark(args):
    import cv2
    import numpy as np
    from PIL import Image
    from vision_npu.noe import process_evidence
    if args.hub is None:
        raise SystemExit('mode=model needs --hub or CIX_MODEL_HUB (an official CIX Model Hub checkout)')
    image = (args.hub / 'models/ComputeVision/Object_Detection/onnx_yolov8_n/test_data/000000008762.jpg'
             if args.model == 'yolov8n' else
             args.hub / 'models/ComputeVision/Pose_Estimation/onnx_handpose/test_data/image_2021-02-04_20-06-04.jpg')
    size = 640 if args.model == 'yolov8n' else 256
    rgb = np.asarray(Image.open(image).convert('RGB'))
    if args.model == 'yolov8n':
        rgb = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)  # exactly the official YOLO example
    tensor = np.ascontiguousarray(cv2.resize(rgb, (size, size)).transpose(2, 0, 1)[None], dtype=np.float32) / 255
    engine = make_engine(args.model, args.backend)
    evidence = process_evidence()
    times, native = [], []
    start, cpu = time.perf_counter(), time.process_time()
    try:
        first_start = time.perf_counter()
        output = engine.forward([tensor])
        first_ms = (time.perf_counter() - first_start) * 1000
        for _ in range(args.repeats):
            a = time.perf_counter()
            output = engine.forward([tensor])
            times.append((time.perf_counter() - a) * 1000)
            if args.backend == 'npu':
                native.append(engine.last_native_ms)
        measurements = resources(start, cpu)
        result = dict(model=args.model, backend=engine.backend, mock=engine.mock,
                      load_ms=engine.load_ms, first_ms=first_ms, warm_ms=summary(times),
                      native_ms=summary(native), tensor_metadata=engine.tensor_metadata,
                      image=str(image), input_shape=list(tensor.shape), **measurements, **evidence)
        np.savez(OUT / f'{args.model}-{args.backend}-outputs.npz', **{f'output{i}':x for i,x in enumerate(output)})
        (OUT / f'{args.model}-{args.backend}.json').write_text(json.dumps(result, indent=2))
        print(json.dumps(result), flush=True)
    finally:
        engine.close()


def replay(args):
    import cv2
    import numpy as np
    from gesture_dataset.learned_runtime import resolve_learned_model_path
    from gesture_dataset.svm_classifier import geometry_features, load_gesture_model
    from vision_npu.handpose import CixHandPose
    from vision_npu.noe import process_evidence
    reference = json.loads((OUT / 'mediapipe-video.json').read_text())
    classifier = load_gesture_model(resolve_learned_model_path())
    engine = make_engine('handpose', args.backend)
    adapter = CixHandPose(engine)
    evidence = process_evidence()
    runs = []
    try:
        for reference_run in reference['runs'][:args.repeats]:
            cap = cv2.VideoCapture(reference['video'])
            rows = []
            start, cpu = time.perf_counter(), time.process_time()
            try:
                for old in reference_run['frames']:
                    t = time.perf_counter()
                    ok, frame = cap.read()
                    if not ok:
                        raise RuntimeError('Video truncated during replay')
                    hand_start = time.perf_counter()
                    hands = []
                    for hand in old['hands']:
                        a = time.perf_counter()
                        prediction = adapter.infer(frame, hand['roi'], hand['handness'])
                        engine_ms = (time.perf_counter() - a) * 1000
                        points = prediction.landmarks
                        features = geometry_features(points)
                        cpu_xy = np.asarray(hand['points'])[:, :2]
                        palm_scale = np.mean(np.linalg.norm(cpu_xy[[5,9,13,17]] - cpu_xy[0], axis=1))
                        hands.append(dict(handness=prediction.handness, points=points.tolist(),
                                          prediction=label(classifier, points, prediction.handness),
                                          roi=list(prediction.roi), hand_ms=engine_ms,
                                          feature_shape=list(features.shape),
                                          error_to_mediapipe_px=float(np.mean(np.linalg.norm(points[:, :2] - cpu_xy, axis=1))),
                                          nme_to_mediapipe=float(np.mean(np.linalg.norm(points[:, :2] - cpu_xy, axis=1)) / palm_scale)))
                    rows.append(dict(frame=old['frame'], hands=hands,
                                     hand_stage_ms=(time.perf_counter() - hand_start) * 1000,
                                     frame_ms=(time.perf_counter() - t) * 1000,
                                     # Cached ROI time is only an estimate of the hybrid total.
                                     estimated_hybrid_ms=old['frame_ms'] + (time.perf_counter() - hand_start) * 1000))
            finally:
                cap.release()
            metrics = resources(start, cpu)
            run = dict(repeat=reference_run['repeat'], frames=rows,
                       frame_ms=summary([x['frame_ms'] for x in rows]),
                       hand_stage_ms=summary([x['hand_stage_ms'] for x in rows]),
                       estimated_hybrid_ms=summary([x['estimated_hybrid_ms'] for x in rows]), **metrics)
            run['throughput_fps_with_cached_rois'] = len(rows) / run['wall_s']
            runs.append(run)
            print('handpose', args.backend, 'run', run['repeat'], run['hand_stage_ms'], flush=True)
        result = dict(backend=engine.backend, mock=engine.mock, load_ms=engine.load_ms,
                      tensor_metadata=engine.tensor_metadata, runs=runs, **evidence,
                      note='CPU MediaPipe supplies cached ROIs and handedness; model disagreement is not human GT accuracy. No business publishing.')
        (OUT / f'handpose-video-{args.backend}.json').write_text(json.dumps(result, indent=2))
    finally:
        engine.close()


def main():
    global OUT
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode', choices=['prepare-video', 'hybrid', 'model', 'replay'])
    ap.add_argument('--model', choices=['yolov8n', 'handpose'], default='handpose')
    ap.add_argument('--backend', choices=['cpu', 'npu'], default='npu')
    ap.add_argument('--video', type=Path, default=OUT / 'asl_hand.25fps.mp4')
    ap.add_argument('--repeats', type=int, default=3)
    ap.add_argument('--max-frames', type=int, default=100000)
    ap.add_argument('--output-dir', type=Path, default=OUT)
    ap.add_argument('--hub', type=Path, default=HUB,
                    help='official CIX Model Hub checkout (or env CIX_MODEL_HUB); needed for mode=model')
    args = ap.parse_args()
    if args.repeats < 1 or args.max_frames < 1:
        ap.error('repeats and max-frames must be positive')
    OUT = args.output_dir
    OUT.mkdir(parents=True, exist_ok=True)
    {'prepare-video': prepare_video, 'hybrid': prepare_video, 'model': model_benchmark, 'replay': replay}[args.mode](args)


if __name__ == '__main__':
    main()
