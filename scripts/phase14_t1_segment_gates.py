#!/usr/bin/env python3
"""T1 segment gates A2/A3/A4 and closed-loop first-divergence search; shadow-only.

Inputs: native per-frame trace (phase14_capture_native_trace.py) and the same video.
A1b: own warp of NATIVE ROI -> landmarks vs native landmarks.
A2: own landmarks->ROI on NATIVE landmarks vs native hand_rects_from_landmarks.
A3: own palm decode on frames where native palm ran vs native hand_rects_from_palm_detections.
A4: palm gate rule, association (as implemented, and source-faithful variant with
    intra-stream dedupe), presence decision on NATIVE ROIs.
Closed loop: own pipeline with own state; first frame whose ROI deviates
(center > 5% hand size, or angle > 10 deg, or ROI count differs).
Consistency against native MediaPipe only; no human ground truth.
"""
import argparse
import json
import math
from pathlib import Path
import sys

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'scripts')]
from phase14_mediapipe_cpu import graph_contract, IndependentHands, iou, rect_box, warp

W, H = 640, 480
CENTER_FRACTION, ANGLE_DEG = 0.05, 10.0


def px(r):
    return np.array([r['x']*W, r['y']*H, r['w']*W, r['h']*H, r['rotation']], np.float64)


def angle_deg(a, b):
    return abs(math.degrees((a-b+math.pi) % (2*math.pi)-math.pi))


def match(own, native):
    """Greedy nearest-center pairing; returns pairs and unmatched counts."""
    pairs, left = [], list(range(len(own)))
    for j, n in enumerate(native):
        if not left:
            break
        i = min(left, key=lambda k: np.linalg.norm(own[k][:2]-n[:2])); left.remove(i); pairs.append((i, j))
    return pairs


def hand_size(rect, from_landmarks, spec):
    scale = spec['tracking_transform' if from_landmarks else 'palm_transform']['scale_x']
    return max(rect[2], rect[3])/scale


def compare(own, native, origins, spec):
    rows = []
    for i, j in match(own, native):
        size = hand_size(native[j], origins[j], spec)
        offset = float(np.linalg.norm(own[i][:2]-native[j][:2]))
        rows.append(dict(center_px=offset, center_fraction=offset/size, angle_deg=angle_deg(own[i][4], native[j][4]),
                         size_ratio=float(max(own[i][2:4])/max(native[j][2:4])), hand_size_px=size))
    return rows


def deviates(rows, n_own, n_native):
    return n_own != n_native or any(r['center_fraction'] > CENTER_FRACTION or r['angle_deg'] > ANGLE_DEG for r in rows)


def associate_as_implemented(palm, prev, threshold):
    rois = list(palm)
    for rect in prev:
        rois = [r for r in rois if iou(rect_box(rect), np.array([rect_box(r)]))[0] <= threshold]
        rois.append(rect)
    return rois


def associate_source_faithful(palm, prev, threshold):
    """association_calculator.h: first non-empty stream seeds, every later element (same
    stream included) erases earlier overlaps with IoU > threshold, then is appended."""
    streams = [s for s in (palm, prev) if len(s)]
    if not streams:
        return []
    result = [streams[0][0]]
    for element in [*streams[0][1:], *[e for s in streams[1:] for e in s]]:
        result = [r for r in result if iou(rect_box(element), np.array([rect_box(r)]))[0] <= threshold]
        result.append(element)
    return result


def projected_xy(raw, padded, spec):
    """Same projection as IndependentHands.process (crop pixels -> source pixels)."""
    o = spec['landmark']; norm = raw.reshape(21, 3)[:, :2]/[o['input_image_width'], o['input_image_height']]
    c, s = math.cos(padded[4]), math.sin(padded[4]); rot = np.array([[c, -s], [s, c]])
    return ((norm-.5)*padded[2:4])@rot.T+padded[:2]


def same_rects(a, b, tol=1e-4):
    return len(a) == len(b) and all(np.allclose(x, y, atol=tol*max(W, H)) for x, y in zip(a, b))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--trace', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--backend', choices=['tflite', 'onnx'], default='tflite')
    args = ap.parse_args()
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    cache = ROOT/'.cache/vision-npu-phase14-t1'
    spec = graph_contract(ROOT/'.cache/vision-npu-phase14/S5-cpu/run-0/graph.pbtxt', cache/'upstream')
    trace = json.loads(Path(args.trace).read_text())
    graph_text = (Path(args.trace).parent/'graph.pbtxt').read_text()
    cv2.setNumThreads(1)
    gate = IndependentHands(spec, cache/'models', args.backend)   # open-loop helper (state unused)
    loop = IndependentHands(spec, cache/'models', args.backend)   # closed loop, own state
    cap = cv2.VideoCapture(trace['source_video'])
    a1b, a2, a3, a4_gate, a4_assoc, a4_presence, closed = [], [], [], [], [], [], []
    for f in trace['frames']:
        ok, frame = cap.read()
        if not ok:
            raise RuntimeError('Truncated video')
        small = cv2.resize(frame, (W, H), interpolation=cv2.INTER_LINEAR); rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        i = f['frame']
        prev = [px(r) for r in (f['gated_prev_hand_rects_from_landmarks'] or [])]
        palm = [px(r) for r in (f['hand_rects_from_palm_detections'] or [])]
        final = [px(r) for r in (f['hand_rects'] or [])]
        from_lm = [any(np.allclose(r, p, atol=1e-6) for p in prev) for r in final]
        # A2: ROI generation from native landmarks.
        for lm, nr in zip(f['multi_hand_landmarks'] or [], f['hand_rects_from_landmarks'] or []):
            xy = np.array(lm)[:, :2]*[W, H]; own = gate.roi_from_landmarks(xy); nat = px(nr)
            a2.append(dict(frame=i, **compare([own], [nat], [True], spec)[0]))
        # A3: palm decode, only where native palm ran.
        if f['palm_ran']:
            own = gate.detect(rgb)
            rows = compare(own, palm, [False]*len(palm), spec)
            a3.append(dict(frame=i, own=len(own), native=len(palm), rows=rows, deviates=deviates(rows, len(own), len(palm))))
        # A4a: palm gate rule on native previous ROIs.
        a4_gate.append(dict(frame=i, native=f['palm_ran'], own=len(prev) < loop.max_hands))
        # A4b: association on native inputs.
        impl = associate_as_implemented(palm, prev, spec['association_iou'])
        faithful = associate_source_faithful(palm, prev, spec['association_iou'])
        a4_assoc.append(dict(frame=i, implemented_equal=same_rects(impl, final), faithful_equal=same_rects(faithful, final),
                             n_native=len(final), n_impl=len(impl), n_faithful=len(faithful)))
        # A4c: presence decision on native ROIs.
        native_presence = f.get('handlandmarkcpu__hand_presence_score', [])
        native_lm = iter(f['multi_hand_landmarks'] or [])
        for k, rect in enumerate(final):
            tensor, padded = warp(rgb, rect.astype(np.float32), spec['hand_tensor']['output_tensor_width'], cv2.BORDER_REPLICATE)
            result = gate.hand(tensor); p = float(result['Identity_1'][0, 0])
            n = native_presence[k] if k < len(native_presence) else None
            a4_presence.append(dict(frame=i, own=p, native=n, decision_equal=None if n is None else (p > spec['presence']) == (n > spec['presence'])))
            # A1b: own image->tensor warp on the NATIVE ROI, then landmarks, vs native landmarks.
            if n is not None and n > spec['presence']:
                ref = np.array(next(native_lm))[:, :2]*[W, H]
                xy = projected_xy(result['Identity'], padded, spec)
                err = np.linalg.norm(xy-ref, axis=1)
                a1b.append(dict(frame=i, mean_px=float(err.mean()), max_px=float(err.max()),
                                max_fraction=float(err.max()/hand_size(rect, from_lm[k], spec))))
        # Closed loop with own state.
        loop.process(small)
        own_rois = [np.asarray(r, np.float64) for r in loop.last_rois]
        rows = compare(own_rois, final, from_lm, spec)
        closed.append(dict(frame=i, own_palm_ran=loop.last_palm_ran, native_palm_ran=f['palm_ran'],
                           n_own=len(own_rois), n_native=len(final), rows=rows,
                           deviates=deviates(rows, len(own_rois), len(final))))
    # Episodes: transitions matched -> deviating, each classified at its first frame.
    episodes = []
    for k, c in enumerate(closed):
        if c['deviates'] and (k == 0 or not closed[k-1]['deviates']):
            prior = [max([r['center_fraction'] for r in closed[j]['rows']] or [0]) for j in range(max(0, k-5), k)]
            if c['own_palm_ran'] != c['native_palm_ran']:
                cause = 'palm_gate_differs (own %s, native %s)' % (c['own_palm_ran'], c['native_palm_ran'])
            elif c['n_own'] != c['n_native']:
                a3k = next((x for x in a3 if x['frame'] == c['frame']), None)
                cause = 'roi_count_differs; palm decode ' + ('differs' if a3k and a3k['deviates'] else 'agrees/not run')
            else:
                cause = 'roi_geometry_drift' if prior and prior[-1] > 0.5*CENTER_FRACTION else 'roi_geometry_jump'
            end = next((j for j in range(k, len(closed)) if not closed[j]['deviates']), len(closed))
            episodes.append(dict(start=c['frame'], end_exclusive=end, cause=cause, prior_center_fraction=prior,
                                 n_own=c['n_own'], n_native=c['n_native'], rows=c['rows']))
    def summary(values):
        v = np.asarray(values, np.float64)
        return dict(n=int(v.size), mean=float(v.mean()), p95=float(np.percentile(v, 95)), max=float(v.max())) if v.size else None
    result = dict(
        shadow_only=True, production_changed=False, backend=args.backend, videos=1,
        criteria=dict(center_fraction=CENTER_FRACTION, angle_deg=ANGLE_DEG,
                      hand_size='native ROI long side / graph expansion scale (tracking 2.0, palm 2.6)'),
        graph_has_smoothing_calculator='Smoothing' in graph_text,
        A1b_own_warp_on_native_roi=dict(mean_px=summary([r['mean_px'] for r in a1b]), max_px=summary([r['max_px'] for r in a1b]),
                                        max_fraction=summary([r['max_fraction'] for r in a1b]),
                                        worst_frames=sorted(a1b, key=lambda r: -r['max_px'])[:8]),
        A2_roi_from_landmarks=dict(center_px=summary([r['center_px'] for r in a2]), angle_deg=summary([r['angle_deg'] for r in a2]),
                                   size_ratio_minus_1=summary([abs(r['size_ratio']-1) for r in a2]),
                                   deviating=sum(r['center_fraction'] > CENTER_FRACTION or r['angle_deg'] > ANGLE_DEG for r in a2)),
        A3_palm_decode=dict(frames=len(a3), count_mismatch=sum(x['own'] != x['native'] for x in a3),
                            deviating_frames=sum(x['deviates'] for x in a3),
                            center_px=summary([r['center_px'] for x in a3 for r in x['rows']]),
                            angle_deg=summary([r['angle_deg'] for x in a3 for r in x['rows']]),
                            size_ratio_minus_1=summary([abs(r['size_ratio']-1) for x in a3 for r in x['rows']]),
                            first_mismatch=[x['frame'] for x in a3 if x['deviates']][:10]),
        A4_palm_gate=dict(frames=len(a4_gate), disagreements=[x['frame'] for x in a4_gate if x['native'] != x['own']]),
        A4_association=dict(frames=len(a4_assoc), implemented_mismatch=[x['frame'] for x in a4_assoc if not x['implemented_equal']],
                            source_faithful_mismatch=[x['frame'] for x in a4_assoc if not x['faithful_equal']]),
        A4_presence=dict(observations=len(a4_presence), with_native=sum(x['native'] is not None for x in a4_presence),
                         decision_mismatch=[x['frame'] for x in a4_presence if x['decision_equal'] is False],
                         abs_diff=summary([abs(x['own']-x['native']) for x in a4_presence if x['native'] is not None])),
        closed_loop=dict(frames=len(closed), deviating_frames=sum(c['deviates'] for c in closed),
                         palm_gate_disagreements=sum(c['own_palm_ran'] != c['native_palm_ran'] for c in closed),
                         first_divergence=episodes[0]['start'] if episodes else None, episodes=episodes))
    (out/'results.json').write_text(json.dumps(result, indent=2)+'\n')
    (out/'per-frame.json').write_text(json.dumps(dict(A1b=a1b, A2=a2, A3=a3, A4_gate=a4_gate, A4_assoc=a4_assoc,
                                                      A4_presence=a4_presence, closed=closed))+'\n')
    brief = {k: v for k, v in result.items() if k != 'closed_loop'}
    brief['closed_loop'] = {k: v for k, v in result['closed_loop'].items() if k != 'episodes'}
    brief['episodes'] = [(e['start'], e['end_exclusive'], e['cause']) for e in episodes]
    print(json.dumps(brief, indent=1))


if __name__ == '__main__':
    main()
