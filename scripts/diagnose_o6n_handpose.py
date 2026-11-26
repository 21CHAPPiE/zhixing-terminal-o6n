#!/usr/bin/env python3
"""Same-input FP32 unoptimized / CPU optimized / CIX INT8 artifact diagnosis.

MediaPipe is a separate network reference, never an FP32 copy of handpose.
Output-only quantization emulation does not reproduce CIX internal quantization.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np
import onnx
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src')]
from vision_npu.noe import NoeEngine, process_evidence
from vision_npu.handpose import prepare_roi, decode_landmarks
from gesture_dataset.learned_runtime import resolve_learned_model_path
from gesture_dataset.svm_classifier import load_gesture_model

OUT = ROOT / '.cache/vision-npu-phase-e'
MODEL = ROOT / '.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx'
CIX = MODEL.with_suffix('.cix')


def stats(values):
    a=np.asarray(values,dtype=float)
    return dict(n=int(a.size),p50=float(np.percentile(a,50)),p95=float(np.percentile(a,95)),mean=float(a.mean()),max=float(a.max())) if a.size else None


def session(optimization):
    options=ort.SessionOptions();options.intra_op_num_threads=2;options.inter_op_num_threads=1
    options.graph_optimization_level=optimization
    return ort.InferenceSession(str(MODEL),options,providers=['CPUExecutionProvider'])


def run(args):
    OUT.mkdir(exist_ok=True,parents=True)
    ref=json.loads((ROOT/'.cache/vision-npu/mediapipe-video.json').read_text())
    cap=cv2.VideoCapture(ref['video'])
    raw_model=onnx.load(str(MODEL));onnx.checker.check_model(raw_model)
    arrays=[onnx.numpy_helper.to_array(x) for x in raw_model.graph.initializer]
    origins=dict(onnx_sha256=hashlib.file_digest(MODEL.open('rb'),'sha256').hexdigest(),
                 cix_sha256=hashlib.file_digest(CIX.open('rb'),'sha256').hexdigest(),
                 float_weight_dtypes=dict(Counter(str(x.dtype) for x in arrays)),
                 ir_version=raw_model.ir_version,opset=[v.version for v in raw_model.opset_import],
                 graph_nodes=len(raw_model.graph.node),cpu_runtime=ort.__version__,
                 artifact_correspondence='Official Model Hub same directory/revision and cfg; original build manifest unavailable')
    a=session(ort.GraphOptimizationLevel.ORT_DISABLE_ALL)
    b=session(ort.GraphOptimizationLevel.ORT_ENABLE_ALL)
    classifier=load_gesture_model(resolve_learned_model_path())
    rows=[];outputs=[];calibration=[]
    timings={k:[] for k in ['fp32_unoptimized','cpu_optimized','npu_wrapper']}
    start=time.perf_counter()
    try:
        with NoeEngine(CIX,capture_raw=True) as npu:
            device=process_evidence();desc,dtype=npu.outputs[0]
            limits=np.iinfo(dtype);low=(limits.min+desc.zero_point)/desc.scale;high=(limits.max+desc.zero_point)/desc.scale
            for old in ref['runs'][0]['frames'][:args.max_frames]:
                ok,frame=cap.read()
                if not ok:raise RuntimeError('Video decode failed')
                for hand in old['hands']:
                    tensor,roi=prepare_roi(frame,hand['roi'])
                    # Input quantization roundtrip preserves these original 8-bit pixels.
                    inp_desc,_=npu.inputs[0]
                    quant=np.round(tensor*inp_desc.scale-inp_desc.zero_point).clip(0,255).astype(np.uint8)
                    restored=(quant.astype(np.float32)+inp_desc.zero_point)/inp_desc.scale
                    t=time.perf_counter();pa=a.run(None,{a.get_inputs()[0].name:tensor})[0].reshape(42);ta=(time.perf_counter()-t)*1000
                    t=time.perf_counter();pb=b.run(None,{b.get_inputs()[0].name:tensor})[0].reshape(42);tb=(time.perf_counter()-t)*1000
                    t=time.perf_counter();pc=npu.forward([tensor])[0];tc=(time.perf_counter()-t)*1000
                    q=np.frombuffer(npu.last_raw_outputs[0],dtype=dtype)
                    assert np.array_equal(pc,(q.astype(np.float32)+desc.zero_point)/desc.scale)
                    qe=np.clip(np.round(pa*desc.scale-desc.zero_point),limits.min,limits.max).astype(dtype)
                    emu=(qe.astype(np.float32)+desc.zero_point)/desc.scale
                    variants={'a':pa,'b':pb,'c':pc,'output_only_emulator':emu}
                    points={k:decode_landmarks(v,roi) for k,v in variants.items()}
                    names={k:classifier.predict(v,hand['handness']).label for k,v in points.items()}
                    point_error=lambda x,y:float(np.mean(np.linalg.norm(x[:,:2]-y[:,:2],axis=1)))
                    row=dict(frame=old['frame'],handness=hand['handness'],roi=list(roi),
                        input_roundtrip_max=float(np.max(np.abs(tensor-restored))),
                        a_b_max=float(np.max(np.abs(pa-pb))),a_b_error_px=point_error(points['a'],points['b']),
                        a_c_error_px=point_error(points['a'],points['c']),
                        a_output_quant_only_error_px=point_error(points['a'],points['output_only_emulator']),
                        residual_after_output_quant_emulation_px=point_error(points['output_only_emulator'],points['c']),
                        normalized_residual_unsaturated=[float(x) for x in np.abs(pa-pc)[(q!=limits.max)&(q!=limits.min)]],
                        fp32_outside_output_range=int(((pa>high)|(pa<low)).sum()),
                        saturated=int(((q==limits.max)|(q==limits.min)).sum()),
                        raw_labels=names,mediapipe_label=hand['prediction']['raw_label'],
                        output_layout_alternative_error_px=point_error(points['a'],decode_landmarks(pc.reshape(2,21).T.reshape(-1),roi)),
                        xy_swapped_error_px=point_error(points['a'],decode_landmarks(pc.reshape(21,2)[:,::-1].reshape(-1),roi)),
                        npu_stages_ms=npu.last_timings_ms.copy())
                    rows.append(row);outputs.append(np.stack([pa,pb,pc,emu]))
                    for name,value in [('fp32_unoptimized',ta),('cpu_optimized',tb),('npu_wrapper',tc)]:timings[name].append(value)
                    if old['frame']%10==0 and len(calibration)<32:calibration.append(tensor[0].copy())
                if old['frame']%50==0:print('diagnosed frame',old['frame'],flush=True)
            official_cal=np.load(OUT/'official-cal.npy',allow_pickle=False)
            # Keep the published single-image calibration input unchanged.
            calibration_results={}
            for color,data in [('as_published',official_cal),('channel_reversed',official_cal[:,::-1].copy())]:
                pa=a.run(None,{a.get_inputs()[0].name:data})[0].reshape(42)
                pc=npu.forward([data])[0]
                calibration_results[color]=dict(fp32_output=pa.tolist(),npu_output=pc.tolist(),
                    normalized_mean_point_error=float(np.mean(np.linalg.norm(pa.reshape(21,2)-pc.reshape(21,2),axis=1))),
                    saturation=int((np.frombuffer(npu.last_raw_outputs[0],dtype=dtype)==limits.max).sum()))
            # BGR is a diagnostic perturbation only; no production color change.
            color_rows=[]
            cap.set(cv2.CAP_PROP_POS_FRAMES,0)
            for old in ref['runs'][0]['frames'][:args.max_frames]:
                ok,frame=cap.read()
                if not ok:break
                if old['frame']%14:continue
                for hand in old['hands']:
                    tensor,roi=prepare_roi(frame,hand['roi']);bgr=tensor[:,::-1].copy()
                    pa=a.run(None,{a.get_inputs()[0].name:bgr})[0].reshape(42);pc=npu.forward([bgr])[0]
                    color_rows.append(dict(frame=old['frame'],handness=hand['handness'],
                        cpu_npu_bgr_error_px=float(np.mean(np.linalg.norm((pa-pc).reshape(21,2)*(roi[2]-roi[0],roi[3]-roi[1]),axis=1)))))
            summary=dict(observations=len(rows),unique_videos=1,unique_frames=min(args.max_frames,len(ref['runs'][0]['frames'])),
                fp32_cpu_equivalence=stats([r['a_b_max'] for r in rows]),
                input_quantization_roundtrip=stats([r['input_roundtrip_max'] for r in rows]),
                a_c_error_px=stats([r['a_c_error_px'] for r in rows]),
                output_only_emulator_error_px=stats([r['a_output_quant_only_error_px'] for r in rows]),
                residual_after_output_emulation_px=stats([r['residual_after_output_quant_emulation_px'] for r in rows]),
                unsaturated_coordinate_abs_error=stats([x for r in rows for x in r['normalized_residual_unsaturated']]),
                saturation=sum(r['saturated'] for r in rows),coordinate_count=len(rows)*42,
                fp32_outside_output_range=sum(r['fp32_outside_output_range'] for r in rows),
                raw_svm_agreement={p:sum(r['raw_labels']['a']==r['raw_labels'][p] for r in rows)/len(rows) for p in ['b','c','output_only_emulator']},
                alternative_layout_error_px=stats([r['output_layout_alternative_error_px'] for r in rows]),
                swapped_xy_error_px=stats([r['xy_swapped_error_px'] for r in rows]),
                bgr_diagnostic_error_px=stats([r['cpu_npu_bgr_error_px'] for r in color_rows]),
                runtime_ms={k:stats(v) for k,v in timings.items()},
                no_human_gt=True,no_compile_performed=True)
            result=dict(origins=origins,npu_tensors=npu.tensor_metadata,device=device,
                        output_range=[low,high],rows=rows,summary=summary,
                        calibration=dict(shape=list(official_cal.shape),dtype=str(official_cal.dtype),
                          sha256=hashlib.file_digest((OUT/'official-cal.npy').open('rb'),'sha256').hexdigest(),
                          inference=calibration_results),bgr_diagnostics=color_rows,wall_s=time.perf_counter()-start)
    finally:cap.release()
    np.savez_compressed(OUT/'three-way-outputs.npz',outputs=np.stack(outputs))
    if calibration:np.save(OUT/'candidate-calibration-rgb32.npy',np.stack(calibration))
    (OUT/'three-way.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(summary,indent=2),flush=True)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--max-frames',type=int,default=325)
    run(ap.parse_args())
