"""Opt-in actual CPU vision + actual WS/Runtime + built headless Vue timing."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import time

import cv2
import pytest

ROOT=Path(__file__).resolve().parents[1]
if not (ROOT/'tests/test_o6n_live_software_integration.py').exists():
    pytest.skip('需要原项目的实机联调夹具 tests/test_o6n_live_software_integration.py，不在本仓库中', allow_module_level=True)
spec=importlib.util.spec_from_file_location('vision_stack_fixture',ROOT/'tests/test_o6n_live_software_integration.py')
base=importlib.util.module_from_spec(spec);spec.loader.exec_module(base)
local_stack=base.local_stack
import os
pytestmark=pytest.mark.skipif(os.environ.get('O6N_RUN_VISION_PIPELINE')!='1',reason='Explicit actual vision/browser run required')


@pytest.mark.parametrize('tuned',[False,True])
def test_actual_cpu_vision_to_ws_and_vue_without_actions(local_stack,tuned):
    sys.path.insert(0,str(ROOT/'src'))
    from gesture_pipeline_mediapipe import MediaPipeHandTracker
    from gesture_dataset.learned_runtime import LearnedGestureRuntime,resolve_learned_model_path
    from gesture_ws_payload import normalize_hand_landmarks
    local_stack.control._allowed_origins.add(local_stack.base)
    local_stack.audio._allowed_origins.add(local_stack.base)
    profiler=importlib.util.spec_from_file_location('vision_profile',ROOT/'scripts/profile_o6n_vision_pipeline.py')
    module=importlib.util.module_from_spec(profiler);profiler.loader.exec_module(module)
    browser=importlib.util.spec_from_file_location('vision_browser',ROOT/'tests/software-integration/vision_browser_timing.py')
    bm=importlib.util.module_from_spec(browser);browser.loader.exec_module(bm)
    tag='browser-tuned' if tuned else 'browser-baseline'
    out=ROOT/'.cache/vision-npu-phase-e'/tag;out.mkdir(exist_ok=True,parents=True)
    old_cv_threads=cv2.getNumThreads()
    if tuned:cv2.setNumThreads(1)
    tracker=MediaPipeHandTracker(max_hands=2,input_mirrored=False)
    if tuned:tracker.hands=module.traced_hands(tracker.hands,out,4,False)
    learner=LearnedGestureRuntime.load(resolve_learned_model_path(),'mediapipe')
    cap=cv2.VideoCapture(str(ROOT/'.cache/vision-npu/asl_hand.25fps.mp4'))
    def publish(index):
        start=time.perf_counter()*1000
        ok,frame=cap.read();assert ok
        hands=tracker.update(frame);tracker.update_point_history()
        labels=[]
        for hand in hands:
            if hand.useful:labels.append(learner.update(hand.handness,hand.lm).raw_label)
        payload={'control_enabled':False,'primary_hand':'right','gesture_name':f'vision-shadow-{index}',
                 'shadow_probe':f'vision-shadow-{index}','shadow_frame_start_ms':start,
                 'right':{'gesture':'无','x':.5,'y':.5,'is_active':False,'confidence':0},
                 'left':{'gesture':'无','x':.5,'y':.5,'is_active':False,'confidence':0}}
        for hand in hands:
            if hand.useful:
                side='left' if hand.handness==0 else 'right'
                payload[side]['landmarks']=normalize_hand_landmarks(hand.lm,frame.shape[1],frame.shape[0])
        sent=time.perf_counter()*1000;payload['shadow_sent_monotonic_ms']=sent
        local_stack.control.broadcast('device/rock5a/gesture',payload)
        return dict(file_inference_and_payload_ms=sent-start,raw_cpu_labels=labels)
    try:
        result=asyncio.run(bm.measure(local_stack.base,out,publish,count=32))
        assert len(result['records'])==32
        assert local_stack.runtime.intent_resolver.call_count==0
    finally:
        cap.release();tracker.hands.close();cv2.setNumThreads(old_cv_threads)
