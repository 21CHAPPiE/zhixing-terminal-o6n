#!/usr/bin/env python3
"""Capture actual native MediaPipe input tensors/ROI for equivalence diagnosis."""
import argparse
import json
from pathlib import Path
import sys

import cv2
import numpy as np
import mediapipe as mp
from mediapipe.framework import calculator_pb2
from mediapipe.python import packet_creator,packet_getter

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'scripts'))
from phase14_mediapipe_cpu import graph_contract,warp


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--out',required=True);ap.add_argument('--frames',type=int,default=64);ap.add_argument('--max-captures',type=int,default=24);args=ap.parse_args()
    out=Path(args.out);out.mkdir(parents=True,exist_ok=False)
    original=mp.solutions.hands.Hands(static_image_mode=False,max_num_hands=2,model_complexity=0,min_detection_confidence=.6,min_tracking_confidence=.5)
    config=calculator_pb2.CalculatorGraphConfig();config.ParseFromString(original._graph.binary_config);original.close()
    streams={'palm':'palmdetectioncpu__input_tensor','landmark':'handlandmarkcpu__input_tensor','landmark_output':'handlandmarkcpu__landmark_tensors'}
    for kind,stream in streams.items():
        node=config.node.add();node.name='phase14_debug_'+kind;node.calculator='TensorsToFloatsCalculator'
        node.input_stream.append('TENSORS:'+stream);node.output_stream.append('FLOATS:phase14_'+kind)
    (out/'instrumented-graph.pbtxt').write_text(str(config))
    graph=mp.CalculatorGraph(graph_config=config)
    captured={k:[] for k in streams};metadata={k:[] for k in streams};rects=[];projected=[];current=[0]
    def collect(kind):
        def callback(name,packet):
            if len(captured[kind])<args.max_captures:
                captured[kind].append(np.asarray(packet_getter.get_float_list(packet),np.float32))
                metadata[kind].append(dict(frame=current[0],timestamp=packet.timestamp.value))
        return callback
    for kind in streams:graph.observe_output_stream('phase14_'+kind,collect(kind))
    def roi_callback(name,packet):
        r=packet_getter.get_proto(packet)
        rects.append(dict(frame=current[0],timestamp=packet.timestamp.value,x=r.x_center,y=r.y_center,w=r.width,h=r.height,rotation=r.rotation))
    graph.observe_output_stream('single_hand_rect',roi_callback)
    def projected_callback(name,packet):
        points=packet_getter.get_proto(packet)
        projected.append(dict(frame=current[0],timestamp=packet.timestamp.value,
                              points=[[v.x,v.y,v.z] for v in points.landmark]))
    graph.observe_output_stream('single_hand_landmarks',projected_callback)
    graph.start_run({'model_complexity':packet_creator.create_int(0),'num_hands':packet_creator.create_int(2),'use_prev_landmarks':packet_creator.create_bool(True)})
    cap=cv2.VideoCapture(str(ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'));expected=[]
    try:
        for i in range(args.frames):
            current[0]=i;ok,bgr=cap.read()
            if not ok:raise RuntimeError('Decode failed')
            rgb=cv2.cvtColor(cv2.resize(bgr,(640,480)),cv2.COLOR_BGR2RGB)
            graph.add_packet_to_input_stream('image',packet_creator.create_image_frame(rgb,image_format=mp.ImageFormat.SRGB).at((i+1)*33333))
            graph.wait_until_idle()
            expected.append(rgb)
    finally:
        cap.release();graph.close_all_packet_sources();graph.wait_until_done()
    for kind,values in captured.items():
        if values:np.save(out/(kind+'.npy'),np.stack(values))
    checks=[]
    for kind in ['palm','landmark']:
        for item,tensor in zip(metadata[kind],captured[kind]):
            rgb=expected[item['frame']]
            if kind=='palm':r=[320,240,640,480,0];size=192;border=cv2.BORDER_CONSTANT
            else:
                rr=next(r for r in rects if r['timestamp']==item['timestamp'])
                r=[rr['x']*640,rr['y']*480,rr['w']*640,rr['h']*480,rr['rotation']];size=224;border=cv2.BORDER_REPLICATE
            value,_=warp(rgb,r,size,border)
            checks.append(dict(kind=kind,frame=item['frame'],max_abs=float(np.max(np.abs(value.ravel()-tensor))),mean_abs=float(np.mean(np.abs(value.ravel()-tensor)))))
    result=dict(metadata=metadata,rects=rects,projected=projected,preprocess_checks=checks,shadow_only=True,production_graph_changed=False)
    (out/'metadata.json').write_text(json.dumps(result,indent=2)+'\n')
    print({kind:len(v) for kind,v in captured.items()});print(checks[:4])


if __name__=='__main__':main()
