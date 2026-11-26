#!/usr/bin/env python3
"""File-only phase profiler; tuning and NPU outputs stay in shadow mode.

Uses the existing tracker, model, SVM and learned temporal implementation.
An experimental XNNPACK thread setting is applied only to this process's graph.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import resource
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src')]
import cv2
import numpy as np
from gesture_pipeline_mediapipe import MediaPipeHandTracker
from gesture_dataset.learned_runtime import LearnedGestureRuntime, resolve_learned_model_path
from gesture_dataset.svm_classifier import load_gesture_model
from vision_npu.profiling import read_mediapipe_trace, summarize_trace, stats


def traced_hands(original, folder, threads, tracing):
    from mediapipe.framework import calculator_pb2
    from mediapipe.calculators.tensor import inference_calculator_pb2
    from mediapipe.python.solution_base import SolutionBase
    g=calculator_pb2.CalculatorGraphConfig();g.ParseFromString(original._graph.binary_config)
    original.close()
    if threads:
        for node in g.node:
            if node.calculator=='InferenceCalculatorCpu':
                node.options.Extensions[inference_calculator_pb2.InferenceCalculatorOptions.ext].delegate.xnnpack.num_threads=threads
    if tracing:
        g.profiler_config.enable_profiler=True;g.profiler_config.trace_enabled=True
        g.profiler_config.trace_log_path=str((folder/'trace-').resolve())
        g.profiler_config.trace_log_interval_usec=-1;g.profiler_config.trace_log_count=1
        g.profiler_config.trace_log_capacity=500000
    (folder/'graph.pbtxt').write_text(str(g))
    solution=SolutionBase(graph_config=g,side_inputs={'model_complexity':0,'num_hands':2,'use_prev_landmarks':True},
                          outputs=['multi_hand_landmarks','multi_hand_world_landmarks','multi_handedness'])
    class Wrapper:
        def process(self,image):return solution.process(input_data={'image':image})
        def close(self):solution.close()
    return Wrapper()


def run(args):
    if args.opencv_threads:
        cv2.setNumThreads(args.opencv_threads)  # process local, never system config
    out=ROOT/'.cache/vision-npu-phase-e'/args.tag;out.mkdir(parents=True,exist_ok=True)
    video=ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'
    runs=[];engine=None;device={}
    if args.hybrid:
        from vision_npu.noe import NoeEngine, process_evidence
        engine=NoeEngine(ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.cix')
        device=process_evidence()
    try:
        for repeat in range(args.repeats):
            folder=out/f'run-{repeat}';folder.mkdir(exist_ok=True)
            load_start=time.perf_counter();tracker=MediaPipeHandTracker(max_hands=2,input_mirrored=False)
            if args.trace or args.xnnpack_threads:
                tracker.hands=traced_hands(tracker.hands,folder,args.xnnpack_threads,args.trace)
            load_ms=(time.perf_counter()-load_start)*1000
            classifier=load_gesture_model(resolve_learned_model_path())
            learner=LearnedGestureRuntime(classifier,'mediapipe')
            meters=defaultdict(list);frame_meters=defaultdict(float);frames=[]
            def wrap(fn,name):
                def call(*a,**kw):
                    t=time.perf_counter();value=fn(*a,**kw);frame_meters[name]+=(time.perf_counter()-t)*1000;return value
                return call
            original_resize,original_color=cv2.resize,cv2.cvtColor
            # Only Python-level operations are wrapped; native graph stages use C++ traces.
            tracker.hands.process=wrap(tracker.hands.process,'mediapipe_graph')
            tracker._update_trackers=wrap(tracker._update_trackers,'tracking_assign')
            classifier.distances=wrap(classifier.distances,'svm')
            cap=cv2.VideoCapture(str(video))
            start,cpu=time.perf_counter(),time.process_time()
            try:
                for index in range(args.max_frames):
                    frame_meters.clear();t0=time.perf_counter();ok,frame=cap.read()
                    if not ok:break
                    frame_meters['decode']=(time.perf_counter()-t0)*1000
                    cv2.resize=wrap(original_resize,'color_resize')
                    cv2.cvtColor=wrap(original_color,'color_resize')
                    try:hands=tracker.update(frame)
                    finally:cv2.resize,cv2.cvtColor=original_resize,original_color
                    t=time.perf_counter();tracker.update_point_history();frame_meters['history']+=(time.perf_counter()-t)*1000
                    observations=[]
                    for hand in hands:
                        if not hand.useful:continue
                        points=hand.lm
                        if engine:
                            from vision_npu.handpose import decode_landmarks
                            t=time.perf_counter()
                            x1,y1,x2,y2=map(int,(hand.x1,hand.y1,hand.x2,hand.y2))
                            crop=frame[y1:y2,x1:x2]
                            crop=original_color(crop,cv2.COLOR_BGR2RGB)
                            tensor=np.ascontiguousarray(original_resize(crop,(256,256)).transpose(2,0,1)[None],dtype=np.float32)/255
                            frame_meters['roi_crop_color_resize_normalize']+=(time.perf_counter()-t)*1000
                            output=engine.forward([tensor])[0]
                            for k,v in engine.last_timings_ms.items():frame_meters['npu_'+k]+=v
                            t=time.perf_counter();points=decode_landmarks(output,(x1,y1,x2,y2));frame_meters['coordinate_restore']+=(time.perf_counter()-t)*1000
                        t=time.perf_counter();old_svm=frame_meters['svm']
                        result=learner.update(hand.handness,points)
                        frame_meters['smoothing_gate']+=(time.perf_counter()-t)*1000-(frame_meters['svm']-old_svm)
                        observations.append(dict(handness=hand.handness,points=points.tolist(),
                            raw_label=result.raw_label,stable_label=result.stable_label))
                    frame_meters['total']=(time.perf_counter()-t0)*1000
                    row=dict(frame=index,hands=observations,stages_ms=dict(frame_meters));frames.append(row)
                    for k,v in frame_meters.items():meters[k].append(v)
            finally:
                cv2.resize,cv2.cvtColor=original_resize,original_color
                cap.release();tracker.hands.close()
            wall=time.perf_counter()-start
            traces=[]
            for p in folder.glob('trace-*.binarypb'):traces.extend(read_mediapipe_trace(p))
            r=dict(repeat=repeat,model_construct_ms=load_ms,frames=frames,stages_ms={k:stats(v) for k,v in meters.items()},
                   native_calculators=summarize_trace(traces),trace_process_event_count=len(traces),
                   fps=len(frames)/wall,wall_s=wall,process_cpu_percent=(time.process_time()-cpu)/wall*100,
                   peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024)
            runs.append(r);print(args.tag,repeat,r['fps'],r['stages_ms'].get('total'),flush=True)
    finally:
        if engine:engine.close()
    result=dict(tag=args.tag,hybrid=args.hybrid,source_video=str(video),unique_videos=1,
                xnnpack_threads_override=args.xnnpack_threads,opencv_threads=cv2.getNumThreads(),
                trace_enabled=args.trace,shadow_only=True,model_or_label_changed=False,runs=runs,device=device)
    (out/'results.json').write_text(json.dumps(result,indent=2)+'\n')


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--tag',required=True)
    ap.add_argument('--repeats',type=int,default=3);ap.add_argument('--max-frames',type=int,default=325)
    ap.add_argument('--xnnpack-threads',type=int,default=0);ap.add_argument('--opencv-threads',type=int,default=0)
    ap.add_argument('--trace',action='store_true');ap.add_argument('--hybrid',action='store_true')
    run(ap.parse_args())
