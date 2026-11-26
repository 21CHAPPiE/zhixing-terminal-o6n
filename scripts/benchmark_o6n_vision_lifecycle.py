#!/usr/bin/env python3
"""Resident versus repeated construction; same public frame, warm filesystem."""
import argparse
import json
from pathlib import Path
import sys
import time
import numpy as np
import cv2

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from vision_npu.profiling import stats


def run(backend,count):
    cap=cv2.VideoCapture(str(ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'))
    cap.set(cv2.CAP_PROP_POS_FRAMES,100);ok,frame=cap.read();cap.release();assert ok
    if backend=='npu':
        from vision_npu.noe import NoeEngine
        from vision_npu.handpose import prepare_roi
        tensor,_=prepare_roi(frame,(0,0,frame.shape[1],frame.shape[0]))
        factory=lambda:NoeEngine(ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.cix')
        infer=lambda m:m.forward([tensor]);close=lambda m:m.close()
    else:
        import mediapipe as mp
        factory=lambda:mp.solutions.hands.Hands(max_num_hands=2,model_complexity=0,min_detection_confidence=.6,min_tracking_confidence=.5)
        image=cv2.cvtColor(cv2.resize(frame,(640,480)),cv2.COLOR_BGR2RGB)
        infer=lambda m:m.process(image);close=lambda m:m.close()
    start=time.perf_counter();model=factory();construct=(time.perf_counter()-start)*1000
    try:
        a=time.perf_counter();infer(model);first=(time.perf_counter()-a)*1000
        times=[]
        for _ in range(count):
            a=time.perf_counter();infer(model);times.append((time.perf_counter()-a)*1000)
    finally:close(model)
    fresh=[];construction=[]
    for _ in range(count):
        a=time.perf_counter();model=factory();construction.append((time.perf_counter()-a)*1000)
        try:infer(model)
        finally:close(model)
        fresh.append((time.perf_counter()-a)*1000)
    result=dict(backend=backend,repeats=count,construct_ms=construct,first_inference_ms=first,
                resident_infer_ms=stats(times),repeated_construct_ms=stats(construction),
                repeated_construct_infer_cleanup_ms=stats(fresh),
                note='Same public frame, OS cache not cleared. MediaPipe recreation resets temporal ROI; not a pure allocation-only delta. No control publishing.')
    out=ROOT/'.cache/vision-npu-phase-e';(out/f'lifecycle-{backend}.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--backend',choices=['cpu','npu'],required=True)
    ap.add_argument('--count',type=int,default=12);a=ap.parse_args();run(a.backend,a.count)
