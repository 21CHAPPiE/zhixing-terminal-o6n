#!/usr/bin/env python3
"""Experimental max-hands/CPU threading measurements, no production changes."""
import argparse
import json
from pathlib import Path
import resource
import sys
import time

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
import cv2
from gesture_pipeline_mediapipe import MediaPipeHandTracker
from gesture_dataset.learned_runtime import LearnedGestureRuntime,resolve_learned_model_path
from vision_npu.profiling import read_mediapipe_trace,summarize_trace,stats


def trace_graph(original,folder,max_hands,threads):
    from mediapipe.framework import calculator_pb2
    from mediapipe.calculators.tensor import inference_calculator_pb2
    from mediapipe.python.solution_base import SolutionBase
    graph=calculator_pb2.CalculatorGraphConfig();graph.ParseFromString(original._graph.binary_config);original.close()
    if threads:
        for n in graph.node:
            if n.calculator=='InferenceCalculatorCpu':
                n.options.Extensions[inference_calculator_pb2.InferenceCalculatorOptions.ext].delegate.xnnpack.num_threads=threads
    graph.profiler_config.enable_profiler=True;graph.profiler_config.trace_enabled=True
    graph.profiler_config.trace_log_path=str((folder/'trace-').resolve())
    graph.profiler_config.trace_log_interval_usec=-1;graph.profiler_config.trace_log_count=1
    graph.profiler_config.trace_log_capacity=200000
    (folder/'graph.pbtxt').write_text(str(graph))
    solution=SolutionBase(graph_config=graph,side_inputs={'model_complexity':0,'num_hands':max_hands,'use_prev_landmarks':True},outputs=['multi_hand_landmarks','multi_hand_world_landmarks','multi_handedness'])
    class Wrapper:
        def process(self,image):return solution.process(input_data={'image':image})
        def close(self):solution.close()
    return Wrapper()


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--out',required=True)
    ap.add_argument('--scenario',choices=['A_original','B_threads','single_max2','single_max1'])
    args=ap.parse_args()
    out=Path(args.out);out.mkdir(parents=True,exist_ok=False)
    ref=json.loads((ROOT/'.cache/vision-npu-phase14/S5-cpu/results.json').read_text())
    frames=ref['runs'][0]['frames'];start=0;best=(0,0)
    for i in range(len(frames)+1):
        if i<len(frames) and len(frames[i]['hands'])==1:continue
        if i-start>best[1]-best[0]:best=(start,i)
        start=i+1
    scenarios=[('A_original',2,0,12,0,len(frames)),('B_threads',2,4,1,0,len(frames)),
               ('single_max2',2,0,12,*best),('single_max1',1,0,12,*best)]
    if args.scenario:scenarios=[s for s in scenarios if s[0]==args.scenario]
    results=[]
    for tag,max_hands,threads,cvthreads,first,last in scenarios:
        folder=out/tag;folder.mkdir();cv2.setNumThreads(cvthreads)
        tracker=MediaPipeHandTracker(max_hands=max_hands,input_mirrored=False)
        tracker.hands=trace_graph(tracker.hands,folder,max_hands,threads)
        learner=LearnedGestureRuntime.load(resolve_learned_model_path(),'mediapipe')
        cap=cv2.VideoCapture(ref['source_video']);cap.set(cv2.CAP_PROP_POS_FRAMES,first)
        rows=[];wall=time.perf_counter();cpu=time.process_time()
        try:
            for index in range(first,last):
                t=time.perf_counter();ok,frame=cap.read();decode=(time.perf_counter()-t)*1000
                if not ok:raise RuntimeError('Decode failure')
                tr=time.perf_counter();hands=tracker.update(frame);track_ms=(time.perf_counter()-tr)*1000
                labels=[];tr=time.perf_counter()
                for h in hands:
                    if h.useful:
                        r=learner.update(h.handness,h.lm);labels.append(dict(handness=h.handness,points=h.lm.tolist(),raw=r.raw_label,stable=r.stable_label))
                rows.append(dict(frame=index,decode_ms=decode,graph_and_tracking_ms=track_ms,svm_and_gate_ms=(time.perf_counter()-tr)*1000,total_ms=(time.perf_counter()-t)*1000,hands=labels))
        finally:cap.release();tracker.hands.close()
        elapsed=time.perf_counter()-wall;trace=[]
        for p in folder.glob('trace-*.binarypb'):trace.extend(read_mediapipe_trace(p))
        row=dict(tag=tag,max_num_hands=max_hands,xnnpack_threads_override=threads,opencv_threads=cvthreads,
           source_frame_range=[first,last],source_one_hand_by_frozen_reference=tag.startswith('single'),
           frames=rows,fps=len(rows)/elapsed,cpu_percent=(time.process_time()-cpu)/elapsed*100,
           peak_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,
           stages={key:stats([r[key] for r in rows]) for key in ['decode_ms','graph_and_tracking_ms','svm_and_gate_ms','total_ms']},native=summarize_trace(trace))
        (folder/'results.json').write_text(json.dumps(row,indent=2)+'\n')
        results.append({k:v for k,v in row.items() if k!='frames'});print(tag,row['fps'],row['stages']['total_ms'],flush=True)
    (out/'summary.json').write_text(json.dumps(dict(scenarios=results,independent_videos=1,shadow_only=True,business_actions=0,
        single_hand_segment_selection='Longest contiguous one-useful-hand span in frozen MediaPipe baseline; not human-annotated'),indent=2)+'\n')


if __name__=='__main__':main()
