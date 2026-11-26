#!/usr/bin/env python3
"""Shadow-only same-ROI preprocessing/quantization and FP32 range experiments.

Uses frozen MediaPipe predictions as a consistency reference, never human truth.
New output directories are mandatory; no production model or configuration changes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from vision_npu.noe import NoeEngine, process_evidence
from vision_npu.handpose import decode_landmarks
from gesture_dataset.svm_classifier import load_gesture_model
from gesture_dataset.learned_runtime import resolve_learned_model_path


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def square_roi(points, shape, expansion=1.2, jitter=(0., 0.)):
    xy = np.asarray(points)[:, :2]
    if xy.shape != (21, 2) or not np.isfinite(xy).all():
        raise ValueError('21 finite XY landmarks required')
    low, high = xy.min(0), xy.max(0)
    size = float(np.max(high-low))
    if size <= 0 or expansion <= 0:
        raise ValueError('Degenerate hand or expansion')
    center = (low+high)/2 + np.asarray(jitter)*size
    half = size*expansion/2
    h, w = shape[:2]
    # Match upstream int/truncation, clip without padding, exclusive slice end.
    x1, y1 = max(0, int(center[0]-half)), max(0, int(center[1]-half))
    x2, y2 = min(w-1, int(center[0]+half)), min(h-1, int(center[1]+half))
    if x2 <= x1 or y2 <= y1:
        raise ValueError('Empty clipped ROI')
    return (x1, y1, x2, y2), size


def preprocess(crop, convention):
    if convention == 'training':
        image = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_CUBIC)
        value = (image.astype(np.float32)-128.)/256.
    elif convention == 'cix':
        image = cv2.resize(crop[:, :, ::-1], (256, 256), interpolation=cv2.INTER_LINEAR)
        value = image.astype(np.float32)/255.
    elif convention == 'raw_bgr':
        value = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_CUBIC).astype(np.float32)
    elif convention == 'bgr01':
        value = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_CUBIC).astype(np.float32)/255.
    else:
        raise ValueError(convention)
    return np.ascontiguousarray(value.transpose(2, 0, 1)[None])


def comparison(a, b, scales):
    error = np.linalg.norm(np.asarray(a)-np.asarray(b), axis=-1)
    normalized = error/np.asarray(scales)[:, None]
    return dict(observations=len(error), mean_px=float(error.mean()),
                p50_px=float(np.median(error)), p95_px=float(np.percentile(error, 95)),
                nme=float(normalized.mean()), pck_005=float((normalized <= .05).mean()),
                pck_010=float((normalized <= .1).mean()), per_joint_mean_px=error.mean(0).tolist())


def make_session(model):
    import onnxruntime as ort
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 2
    opt.inter_op_num_threads = 1
    opt.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    return ort.InferenceSession(str(model), opt, providers=['CPUExecutionProvider'])


def run_s1(args):
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    ref = json.loads(Path(args.reference).read_text())
    model = Path(args.model)
    session = make_session(model)
    clf = load_gesture_model(resolve_learned_model_path())
    cv2.setNumThreads(1)
    cap = cv2.VideoCapture(ref['video'])
    rows, predictions, tensors, frame_hashes = [], [], [], []
    timings = {k: [] for k in ['training_fp32', 'cix_fp32', 'npu']}
    start = time.perf_counter()
    try:
        with NoeEngine(args.cix, capture_raw=True) as npu:
            desc, dtype = npu.outputs[0]
            limits = np.iinfo(dtype) if np.issubdtype(dtype, np.integer) else None
            real_range = [(v+desc.zero_point)/desc.scale for v in [limits.min, limits.max]] if limits else None
            evidence = process_evidence()
            for old in ref['runs'][0]['frames']:
                ok, frame = cap.read()
                if not ok:
                    raise RuntimeError('Incomplete video')
                frame_hashes.append(hashlib.sha256(frame.tobytes()).hexdigest())
                for hand in old['hands']:
                    mp = np.asarray(hand['points'], dtype=np.float32)[:, :2]
                    roi, scale = square_roi(mp, frame.shape)
                    x1, y1, x2, y2 = roi
                    crop = frame[y1:y2, x1:x2]
                    tr, ci = preprocess(crop, 'training'), preprocess(crop, args.reference_convention)
                    values = []
                    for name, tensor in [('training_fp32', tr), ('cix_fp32', ci)]:
                        t = time.perf_counter()
                        values.append(session.run(None, {session.get_inputs()[0].name: tensor})[0].reshape(42))
                        timings[name].append((time.perf_counter()-t)*1000)
                    npu_input = ci if args.npu_convention == 'cix' else preprocess(crop, 'raw_bgr')
                    indesc, intype = npu.inputs[0]
                    if np.issubdtype(intype, np.integer):
                        ilim = np.iinfo(intype)
                        ilo, ihi = [(v+indesc.zero_point)/indesc.scale for v in [ilim.min, ilim.max]]
                        if npu_input.min() < ilo-1e-5 or npu_input.max() > ihi+1e-5:
                            raise ValueError('Input convention exceeds compiled input range; refuse silent clipping')
                    t = time.perf_counter(); values.append(npu.forward([npu_input])[0])
                    timings['npu'].append((time.perf_counter()-t)*1000)
                    q = np.frombuffer(npu.last_raw_outputs[0], dtype=dtype)
                    reconstructed = (np.rint(values[-1]*desc.scale-desc.zero_point).astype(dtype)
                                     if limits else values[-1].astype(dtype))
                    if not np.array_equal(q, reconstructed):
                        raise AssertionError('Quantized code reconstruction mismatch')
                    pts = [decode_landmarks(v, roi)[:, :2] for v in values]
                    predictions.append(np.stack([mp, *pts]))
                    labels = [clf.predict(np.column_stack([p, np.zeros(21)]), hand['handness']).label
                              for p in [mp, *pts]]
                    rows.append(dict(frame=old['frame'], handness=hand['handness'], roi=list(roi), hand_scale=scale,
                                     labels=labels, low=int((q == limits.min).sum()) if limits else None,
                                     high=int((q == limits.max).sum()) if limits else None,
                                     fp32_outside=int(((values[1 if args.npu_convention == 'cix' else 0] < real_range[0]) |
                                                       (values[1 if args.npu_convention == 'cix' else 0] > real_range[1])).sum()) if limits else None,
                                     raw_codes=q.tolist(), outputs_normalized=[v.tolist() for v in values]))
                    tensors.append(ci[0])
                if old['frame'] % 75 == 0:
                    print('S1 frame', old['frame'], 'hands', len(rows), flush=True)
            metadata = npu.tensor_metadata
    finally:
        cap.release()
    pred = np.stack(predictions); scales = np.array([r['hand_scale'] for r in rows])
    names = ['mediapipe', 'training_fp32', args.reference_convention+'_fp32', 'npu']
    groups = {}
    for group, mask in [('all', np.ones(len(rows), dtype=bool)),
                        ('handness_0', np.array([r['handness'] == 0 for r in rows])),
                        ('handness_1', np.array([r['handness'] == 1 for r in rows]))]:
        groups[group] = {}
        if not mask.any():
            continue
        for a, b in [(1, 0), (2, 0), (3, 0), (3, 2 if args.npu_convention == 'cix' else 1), (1, 2)]:
            item = comparison(pred[mask, a], pred[mask, b], scales[mask])
            selected = [r for r, keep in zip(rows, mask) if keep]
            item['svm_agreement'] = sum(r['labels'][a] == r['labels'][b] for r in selected)/len(selected)
            groups[group][names[a]+'_vs_'+names[b]] = item
    summary = dict(groups=groups, coordinates=len(rows)*42,
                   saturated_high=sum(r['high'] for r in rows) if limits else None,
                   saturated_low=sum(r['low'] for r in rows) if limits else None,
                   fp32_outside=sum(r['fp32_outside'] for r in rows) if limits else None, output_real_range=real_range,
                   npu_input_convention=args.npu_convention,
                   reference_convention=args.reference_convention,
                   runtime_ms={k: dict(p50=float(np.median(v)), p95=float(np.percentile(v, 95))) for k, v in timings.items()},
                   observations=len(rows), unique_videos=1, wall_s=time.perf_counter()-start,
                   normalizer='max(unexpanded MediaPipe XY bbox width,height)',
                   pck_reference='prediction consistency only; no human annotated truth',
                   artifact_limit='same official source directory, original compiler provenance unavailable')
    result = dict(summary=summary, rows=rows, tensors=metadata, process=evidence,
                  model_sha256=digest(model), cix_sha256=digest(args.cix), video_sha256=digest(ref['video']),
                  source_video=ref['video'], decoded_frame_sha256=frame_hashes, mock=False, shadow_only=True)
    (out/'results.json').write_text(json.dumps(result, indent=2)+'\n')
    np.savez_compressed(out/'predictions.npz', points=pred, hand_scales=scales)
    np.save(out/'cix-inputs.npy', np.stack(tensors))
    print(json.dumps(summary, indent=2), flush=True)


def run_s2(args):
    import onnx
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    model = onnx.shape_inference.infer_shapes(onnx.load(args.model))
    all_info = {v.name: v for v in [*model.graph.value_info, *model.graph.output]}
    names = []
    for node in model.graph.node:
        for name in node.output:
            info = all_info.get(name)
            if info and info.type.tensor_type.elem_type == onnx.TensorProto.FLOAT:
                names.append((node.name, name, info))
    del model.graph.output[:]
    model.graph.output.extend([v for _, _, v in names])
    path = out/'all-float-tensors.onnx'; onnx.save(model, path)
    session = make_session(path)
    cal = np.load(args.calibration, allow_pickle=False)
    evaluation = np.load(args.inputs, mmap_mode='r', allow_pickle=False)
    indices = np.unique(np.linspace(0, len(evaluation)-1, args.samples).astype(int))
    maxima = []
    for label, data in [('calibration', cal), ('evaluation', evaluation[indices])]:
        values = []
        for i, tensor in enumerate(data):
            output = session.run(None, {session.get_inputs()[0].name: np.ascontiguousarray(tensor[None])})
            values.append([float(np.max(np.abs(x))) for x in output])
            if i % 20 == 0:
                print('S2', label, i, flush=True)
        maxima.append(np.array(values))
    cm, em = maxima
    rows = []
    for i, (node, name, _) in enumerate(names):
        c = float(cm[:, i].max()); e = float(np.percentile(em[:, i], 95))
        rows.append(dict(order=i, node=node, tensor=name, calibration_absmax=c,
                         evaluation_p95_absmax=e, ratio=e/c if c else None))
    ranking = sorted(rows, key=lambda r: r['ratio'] if r['ratio'] is not None else float('inf'), reverse=True)
    result = dict(rows_topological=rows, ranked=ranking,
                  first_above_125=next((r for r in rows if r['ratio'] and r['ratio'] > 1.25), None),
                  output=rows[-1], calibration_examples=len(cal), evaluation_examples=len(indices),
                  selected_indices=indices.tolist(), calibration_sha256=digest(args.calibration),
                  evaluation_sha256=digest(args.inputs), convention=args.range_convention,
                  limitation='FP32 range proxy only, not quantized intermediate dumps')
    (out/'ranges.json').write_text(json.dumps(result, indent=2)+'\n')
    np.savez_compressed(out/'absmax.npz', calibration=cm, evaluation=em, indices=indices)
    print(json.dumps({k: result[k] for k in ['first_above_125', 'output', 'evaluation_examples']}, indent=2))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('stage', choices=['s1', 's2'])
    ap.add_argument('--out', required=True)
    ap.add_argument('--model', default=str(ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx'))
    ap.add_argument('--cix', default=str(ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.cix'))
    ap.add_argument('--npu-convention', choices=['cix', 'raw_bgr'], default='cix')
    ap.add_argument('--reference-convention', choices=['cix', 'bgr01'], default='cix',
                    help='Second FP32 and unwrapped NPU input convention')
    ap.add_argument('--range-convention', default='Published cal unchanged; eval RGB/LINEAR/255; calibration color provenance uncertain')
    ap.add_argument('--reference', default=str(ROOT/'.cache/vision-npu/mediapipe-video.json'))
    ap.add_argument('--calibration', default=str(ROOT/'.cache/vision-npu-phase-e/official-cal.npy'))
    ap.add_argument('--inputs', default=str(ROOT/'.cache/vision-npu-phase14/S1/cix-inputs.npy'))
    ap.add_argument('--samples', type=int, default=64)
    args = ap.parse_args()
    (run_s1 if args.stage == 's1' else run_s2)(args)


if __name__ == '__main__':
    main()
