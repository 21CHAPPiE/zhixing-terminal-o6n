#!/usr/bin/env python3
"""Real NPU comparison of returned v0 vs official CIX, frozen input cohorts."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from vision_npu.noe import NoeEngine,process_evidence
from vision_npu.handpose import prepare_roi


def digest(path):
    with Path(path).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def build_phase12(folder):
    ref=json.loads((ROOT/'.cache/vision-npu/mediapipe-video.json').read_text())
    cap=cv2.VideoCapture(ref['video']);rows=[];tensors=[]
    try:
        for frame_record in ref['runs'][0]['frames']:
            ok,image=cap.read()
            if not ok:raise RuntimeError('Incomplete frozen video')
            for hand in frame_record['hands']:
                tensor,roi=prepare_roi(image,hand['roi']);tensors.append(tensor[0])
                rows.append(dict(frame=frame_record['frame'],roi=roi,handness=hand['handness']))
    finally:cap.release()
    path=folder/'phase12-rgb-inputs.npy';np.save(path,np.stack(tensors))
    (folder/'phase12-input-metadata.json').write_text(json.dumps(dict(video_sha256=digest(ref['video']),rows=rows),indent=2)+'\n')
    return path


def descriptors(engine):
    info=engine.tensor_metadata
    for side,values in [('inputs',engine.inputs),('outputs',engine.outputs)]:
        for record,(desc,dtype) in zip(info[side],values):
            if np.issubdtype(dtype,np.integer):
                limit=np.iinfo(dtype);record.update(code_min=int(limit.min),code_max=int(limit.max),
                 real_min=float((limit.min+desc.zero_point)/desc.scale),real_max=float((limit.max+desc.zero_point)/desc.scale))
    return info


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--v0',required=True);ap.add_argument('--out',required=True);args=ap.parse_args()
    out=Path(args.out);out.mkdir(parents=True,exist_ok=False);cv2.setNumThreads(1)
    cohorts={'phase12_rgb':build_phase12(out),'S1_rgb':ROOT/'.cache/vision-npu-phase14/S1/cix-inputs.npy',
             'S1_bgr01':ROOT/'.cache/vision-npu-phase14/S1-bgr01/cix-inputs.npy'}
    models={'official':ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.cix','v0':Path(args.v0)}
    evidence={};outputs={};raw_codes={}
    for name,model in models.items():
        with NoeEngine(model,capture_raw=True) as engine:
            evidence[name]=dict(sha256=digest(model),descriptors=descriptors(engine),process=process_evidence(),cohorts={})
            for cohort,path in cohorts.items():
                data=np.load(path,mmap_mode='r',allow_pickle=False);values=[];codes=[];durations=[]
                for tensor in data:
                    t=time.perf_counter();value=engine.forward([tensor[None]])[0];durations.append((time.perf_counter()-t)*1000)
                    values.append(value);codes.append(np.frombuffer(engine.last_raw_outputs[0],dtype=engine.outputs[0][1]).copy())
                outputs[name,cohort]=np.stack(values);raw_codes[name,cohort]=np.stack(codes)
                np.save(out/(name+'-'+cohort+'-outputs.npy'),outputs[name,cohort]);np.save(out/(name+'-'+cohort+'-codes.npy'),raw_codes[name,cohort])
                q=raw_codes[name,cohort];limits=np.iinfo(q.dtype)
                evidence[name]['cohorts'][cohort]=dict(inputs=len(data),input_sha256=digest(path),coordinates=int(q.size),
                  high=int((q==limits.max).sum()),low=int((q==limits.min).sum()),
                  p50_ms=float(np.median(durations)),p95_ms=float(np.percentile(durations,95)))
                print(name,cohort,len(data),flush=True)
    comparison={}
    for cohort in cohorts:
        a,b=outputs['official',cohort],outputs['v0',cohort]
        comparison[cohort]=dict(raw_codes_identical=bool(np.array_equal(raw_codes['official',cohort],raw_codes['v0',cohort])),
                               max_abs_normalized=float(np.max(np.abs(a-b))),mean_normalized=float(np.mean(np.abs(a-b))))
    passed=bool(evidence['official']['descriptors']==evidence['v0']['descriptors'] and all(v['raw_codes_identical'] for v in comparison.values()))
    result=dict(models=evidence,comparisons=comparison,v0_reproduction_passed=passed,real_npu=True,shadow_only=True,
                business_actions=0,gate_criterion='Identical I/O descriptors and raw output codes on all three frozen cohorts; artifact SHA is recorded, not used as the output gate')
    (out/'results.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(comparison,indent=2));print('v0 reproduction passed:',passed)
    return 0 if passed else 2


if __name__=='__main__':raise SystemExit(main())
