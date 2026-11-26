#!/usr/bin/env python3
"""Summarize measured vision evidence. Model agreement is never GT accuracy."""
from collections import Counter
import csv
import json
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / '.cache/vision-npu'


def stats(values):
    a = np.asarray(values)
    return dict(n=int(a.size), p50=float(np.percentile(a, 50)), p95=float(np.percentile(a, 95)),
                mean=float(a.mean())) if a.size else None


def main():
    result = dict(accuracy_against_independent_human_truth=None,
                  reason='No independent labeled hand video was available; metrics below measure backend/model agreement.')
    for name in ('yolov8n', 'handpose'):
        cpu = json.loads((OUT / f'{name}-cpu.json').read_text())
        npu = json.loads((OUT / f'{name}-npu.json').read_text())
        a = np.load(OUT / f'{name}-cpu-outputs.npz')['output0'].reshape(-1)
        b = np.load(OUT / f'{name}-npu-outputs.npz')['output0'].reshape(-1)
        row = dict(cpu=cpu, npu=npu, wrapper_speedup=cpu['warm_ms']['p50'] / npu['warm_ms']['p50'],
                   raw_output_mae=float(np.abs(a - b).mean()))
        if name == 'handpose':
            row['normalized_keypoint_error'] = stats(np.linalg.norm(a.reshape(21,2) - b.reshape(21,2),axis=1))
        result[name] = row
    baseline = json.loads((OUT / 'mediapipe-video.json').read_text())
    cpu = json.loads((OUT / 'handpose-video-cpu.json').read_text())
    npu = json.loads((OUT / 'handpose-video-npu.json').read_text())
    coordinate_error, euclidean_px, nme = [], [], []
    raw_agreement = accepted_agreement = total = saturated = coords = 0
    mp_vs_npu, mp_vs_cpu = [], []
    pairs = []
    for a_run, b_run, mp_run in zip(cpu['runs'], npu['runs'], baseline['runs']):
        assert len(a_run['frames']) == len(b_run['frames']) == len(mp_run['frames'])
        for a_frame, b_frame, mp_frame in zip(a_run['frames'], b_run['frames'], mp_run['frames']):
            assert len(a_frame['hands']) == len(b_frame['hands']) == len(mp_frame['hands'])
            for a, b, mp in zip(a_frame['hands'], b_frame['hands'], mp_frame['hands']):
                assert a['handness'] == b['handness'] == mp['handness']
                a_xy, b_xy = np.asarray(a['points'])[:,:2], np.asarray(b['points'])[:,:2]
                x1,y1,x2,y2 = b['roi']
                an = (a_xy - (x1,y1)) / (x2-x1,y2-y1)
                bn = (b_xy - (x1,y1)) / (x2-x1,y2-y1)
                errs = np.linalg.norm(a_xy-b_xy,axis=1)
                coordinate_error.extend(np.abs(an-bn).ravel())
                euclidean_px.extend(errs)
                scale = np.mean(np.linalg.norm(a_xy[[5,9,13,17]] - a_xy[0], axis=1))
                nme.extend(errs/scale)
                raw_agreement += a['prediction']['raw_label'] == b['prediction']['raw_label']
                accepted_agreement += a['prediction']['accepted_label'] == b['prediction']['accepted_label']
                total += 1
                saturated += int(np.isclose(bn, 127/162.62403869628906, atol=1e-6).sum())
                coords += bn.size
                mp_vs_npu.append(b['nme_to_mediapipe'])
                mp_vs_cpu.append(a['nme_to_mediapipe'])
                pairs.append(dict(repeat=a_run['repeat'], frame=a_frame['frame'], handness=a['handness'],
                                  cpu_npu_mean_error_px=float(errs.mean()), cpu_label=a['prediction']['raw_label'],
                                  npu_label=b['prediction']['raw_label'], mediapipe_label=mp['prediction']['raw_label']))
    result['video'] = dict(source=baseline['video'], sha256=baseline['sha256'],
                           frames_per_repeat=len(baseline['runs'][0]['frames']), repeats=len(baseline['runs']),
                           handed_observations=total, cpu_npu_pixel_error=stats(euclidean_px),
                           cpu_npu_normalized_roi_coordinate_mae=float(np.mean(coordinate_error)),
                           cpu_npu_palm_normalized_error=stats(nme),
                           same_model_raw_svm_agreement=raw_agreement/total,
                           same_model_accepted_svm_agreement=accepted_agreement/total,
                           saturated_output_coordinates=saturated, output_coordinate_count=coords,
                           npu_vs_mediapipe_palm_nme=stats(mp_vs_npu), cpu_vs_mediapipe_palm_nme=stats(mp_vs_cpu))
    for key, source in [('mediapipe',baseline), ('cpu_handpose_cached_roi',cpu), ('npu_handpose_cached_roi',npu)]:
        frames = [f for r in source['runs'] for f in r['frames']]
        result['video'][key] = dict(frame_ms=stats([f['frame_ms'] for f in frames]),
                                    process_cpu_percent=[r['process_cpu_percent'] for r in source['runs']],
                                    peak_rss_mib=max(r['peak_rss_mib'] for r in source['runs']),
                                    fps=[r.get('throughput_fps',r.get('throughput_fps_with_cached_rois')) for r in source['runs']])
    hybrid_path = OUT / 'hybrid-video.json'
    if hybrid_path.exists():
        hybrid = json.loads(hybrid_path.read_text())
        frames=[f for r in hybrid['runs'] for f in r['frames']]
        result['video']['real_hybrid_shadow'] = dict(frame_ms=stats([f['frame_ms'] for f in frames]),
            fps=[r['throughput_fps'] for r in hybrid['runs']],
            process_cpu_percent=[r['process_cpu_percent'] for r in hybrid['runs']],
            peak_rss_mib=max(r['peak_rss_mib'] for r in hybrid['runs']))
    providers=Counter()
    for path in OUT.glob('ort-*.json'):
        for event in json.loads(path.read_text()):
            provider=event.get('args',{}).get('provider')
            if provider:
                providers[provider]+=1
    result['actual_ort_profile_nodes'] = dict(providers)
    with (OUT/'frame-comparison.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=pairs[0]);writer.writeheader();writer.writerows(pairs)
    (OUT/'summary.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('yolov8n','handpose')},indent=2))
    # Real model outputs drawn on the same public video frame for manual review.
    capture=cv2.VideoCapture(baseline['video'])
    capture.set(cv2.CAP_PROP_POS_FRAMES,100)
    ok,image=capture.read();capture.release()
    if ok:
        for hand in cpu['runs'][0]['frames'][100]['hands']:
            for x,y,_ in hand['points']:
                cv2.circle(image,(round(x),round(y)),3,(0,255,0),-1)
        for hand in npu['runs'][0]['frames'][100]['hands']:
            for x,y,_ in hand['points']:
                cv2.circle(image,(round(x),round(y)),2,(0,0,255),-1)
        cv2.putText(image,'CPU ONNX green / NPU red',(10,30),cv2.FONT_HERSHEY_SIMPLEX,.6,(255,255,255),2)
        cv2.imwrite(str(OUT/'handpose-cpu-npu-frame100.jpg'),image)


if __name__ == '__main__':
    main()
