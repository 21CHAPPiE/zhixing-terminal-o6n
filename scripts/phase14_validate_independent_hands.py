#!/usr/bin/env python3
"""Run actual CPU networks and an explicit equivalence gate, file-only/shadow."""
import argparse
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'src')]
from phase14_mediapipe_cpu import graph_contract,IndependentHands,Network
from gesture_dataset.svm_classifier import load_gesture_model
from gesture_dataset.learned_runtime import resolve_learned_model_path,LearnedGestureRuntime


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out',required=True)
    ap.add_argument('--frames',type=int,default=325)
    ap.add_argument('--backend',choices=['tflite','onnx'],default='tflite')
    ap.add_argument('--reference',default=str(ROOT/'.cache/vision-npu-phase14/S5-cpu/results.json'))
    args=ap.parse_args();out=Path(args.out);out.mkdir(parents=True,exist_ok=False)
    cache=ROOT/'.cache/vision-npu-phase14-t1'
    spec=graph_contract(ROOT/'.cache/vision-npu-phase14/S5-cpu/run-0/graph.pbtxt',cache/'upstream')
    (out/'graph-contract.json').write_text(json.dumps(spec,indent=2)+'\n')
    cv2.setNumThreads(1);inputs={'palm':[],'landmark':[]}
    def capture(kind,tensor):
        if len(inputs[kind])<24:inputs[kind].append(tensor[0].copy())
    pipeline=IndependentHands(spec,cache/'models',args.backend,capture=capture)
    ref=json.loads(Path(args.reference).read_text());reference=ref['runs'][0]['frames']
    cap=cv2.VideoCapture(ref['source_video']);rows=[];errors=[];matched=handed=labels=0;count_mismatch=0
    learner=LearnedGestureRuntime.load(resolve_learned_model_path(),'mediapipe')
    reference_learner=LearnedGestureRuntime.load(resolve_learned_model_path(),'mediapipe')
    start=time.perf_counter();previous_event={};events=[];ref_previous={};ref_events=[]
    try:
        for index,old in enumerate(reference[:args.frames]):
            t=time.perf_counter();ok,frame=cap.read()
            if not ok:raise RuntimeError('Truncated source video')
            decode=(time.perf_counter()-t)*1000
            small=cv2.resize(frame,(640,480),interpolation=cv2.INTER_LINEAR)
            found,stages=pipeline.process(small)
            records=[];gt=old['hands']
            for hand in found:
                points=np.array(hand['points'],np.float32)
                points[:,0]*=frame.shape[1]/640;points[:,1]*=frame.shape[0]/480;points[:,2]*=frame.shape[1]/640
                # Preserve original area gate before classifying.
                xy=points[:,:2];low=np.maximum(xy.min(0)-20,0);high=np.minimum(xy.max(0)+20,frame.shape[1::-1])
                if np.prod(high-low)<8000:continue
                result=learner.update(hand['handness'],points)
                record={**hand,'points':points.tolist(),'raw_label':result.raw_label,'stable_label':result.stable_label}
                records.append(record)
                key=hand['handness'];event=result.stable_label
                if previous_event.get(key)!=event:events.append([index,key,event]);previous_event[key]=event
            learner.retain({h['handness'] for h in records})
            count_mismatch+=len(records)!=len(gt)
            # Pair by closest wrist, independently report handedness (no forced label match).
            unused=list(records)
            for truth in gt:
                key=truth['handness']
                ref_result=reference_learner.update(key,np.asarray(truth['points'],np.float32))
                event=ref_result.stable_label
                if ref_previous.get(key)!=event:ref_events.append([index,key,event]);ref_previous[key]=event
                if not unused:continue
                tp=np.array(truth['points'])
                chosen=min(unused,key=lambda h:np.linalg.norm(np.array(h['points'])[0,:2]-tp[0,:2]));unused.remove(chosen)
                error=np.linalg.norm(np.array(chosen['points'])[:,:2]-tp[:,:2],axis=1);errors.extend(error.tolist())
                matched+=1;handed+=chosen['handness']==truth['handness'];labels+=chosen['raw_label']==truth['raw_label']
            reference_learner.retain({h['handness'] for h in gt})
            rows.append(dict(frame=index,hands=records,stages_ms=stages,decode_ms=decode))
            if index%75==0:print('frame',index,'hands',len(records),'matched',matched,flush=True)
    finally:cap.release()
    comparison=dict(matched_hands=matched,frame_count_mismatch=count_mismatch,
       mean_px=float(np.mean(errors)) if errors else None,p95_px=float(np.percentile(errors,95)) if errors else None,
       max_px=max(errors) if errors else None,handedness_agreement=handed/matched if matched else None,
       svm_raw_agreement=labels/matched if matched else None,events_equal=events==ref_events)
    threshold=dict(mean_px=.1,p95_px=.5,max_px=1.,handedness_agreement=1.,svm_raw_agreement=1.,frame_count_mismatch=0,events_equal=True)
    passed=bool(matched and comparison['mean_px']<=threshold['mean_px'] and comparison['p95_px']<=threshold['p95_px']
       and comparison['max_px']<=threshold['max_px'] and handed==labels==matched and not count_mismatch and events==ref_events)
    result=dict(backend=args.backend,shadow_only=True,business_actions=0,frames=rows,comparison=comparison,
                gate=dict(thresholds=threshold,numeric_passed=passed,production_switch_allowed=False,
                  strict_graph_only_provenance=False,reason='Graph omits calculator hardcoded defaults/indices; supplement explicitly identified'),
                events=events,reference_events=ref_events,wall_s=time.perf_counter()-start,
                event_scope='Same unmodified LearnedGestureRuntime transition sequence on both sides; full downstream Web/Qt/Action event equivalence not validated')
    (out/'results.json').write_text(json.dumps(result,indent=2)+'\n')
    network_comparison={}
    for kind,base in [('palm','palm_detection_lite'),('landmark','hand_landmark_lite')]:
        if not inputs[kind]:continue
        data=np.stack(inputs[kind]);np.save(out/(kind+'-inputs.npy'),data)
        a=Network(cache/'models'/(base+'.tflite'));b=Network(cache/'models'/(base+'.onnx'),'onnx')
        records=[]
        for tensor in data:
            actual=a(tensor[None]);other=b(tensor[None])
            if set(actual)!=set(other):raise ValueError('Explicit output names changed')
            records.append({name:float(np.max(np.abs(value-other[name]))) for name,value in actual.items()})
        network_comparison[kind]=dict(samples=len(data),max_abs={name:max(r[name] for r in records) for name in records[0]},rows=records)
    (out/'network-equivalence.json').write_text(json.dumps(network_comparison,indent=2)+'\n')
    print(json.dumps(dict(comparison=comparison,gate=result['gate'],network=network_comparison),indent=2),flush=True)


if __name__=='__main__':main()
