#!/usr/bin/env python3
"""FP32 control separating libnoe input conversion from remaining graph error.

Uses already measured NPU outputs, no device access or production changes.
Primary S1 BGR cohort only. Distance terms are NOT an additive decomposition.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from phase14_evaluate_recompiled import ROOT, decoded, frozen_cohorts, output_quantization
from phase14_handpose_experiment import comparison, make_session


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--evaluation',type=Path,required=True)
    ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    measured=json.loads((args.evaluation/'results.json').read_text())
    if not measured.get('real_npu') or not measured.get('shadow_only') or measured.get('production_allowed'):
        raise ValueError('Expected shadow-only measured NPU results')
    cohort='S1_bgr_primary'
    path,rows=frozen_cohorts(ROOT/'.cache/vision-npu-phase14-t1/handpose-recovery/v0-npu-validation')[cohort]
    data=np.load(path,mmap_mode='r',allow_pickle=False)
    scales=np.array([r['hand_scale'] for r in rows])
    cpu=make_session(ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx')
    cache={};result=dict(cohort=cohort,independent_videos=1,reference='FP32 with only actual libnoe input quantization applied',
                         input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),models={},production_allowed=False,
                         limitation='Consistency, no human ground truth. Residual includes graph/weight/internal quantization/compilation effects, not layerwise localization.')
    for name,entry in measured['variants'].items():
        if 'cohorts' not in entry:continue
        if entry['cohorts'][cohort]['input_sha256']!=result['input_sha256']:raise ValueError('Input hash changed')
        desc=entry['tensors']['inputs'][0];dtype=np.dtype(desc['dtype']);wrapped=entry['wrapped_training_normalization']
        key=(wrapped,dtype.str,desc['scale'],desc['zero_point'])
        if key not in cache:
            predictions=[];stats=dict(elements=0,outside_real_range=0,rounded_code_overflow=0)
            for i,tensor in enumerate(data):
                value=np.ascontiguousarray(tensor[None]);value=np.rint(value*255).astype(np.float32) if wrapped else value
                converted,_=output_quantization(value,dtype,desc['scale'],desc['zero_point'])
                if np.issubdtype(dtype,np.integer):
                    lim=np.iinfo(dtype);raw=np.rint(value.astype(np.float64)*desc['scale']-desc['zero_point'])
                    lo,hi=(lim.min+desc['zero_point'])/desc['scale'],(lim.max+desc['zero_point'])/desc['scale']
                    stats['outside_real_range']+=int(((value<lo)|(value>hi)).sum())
                    stats['rounded_code_overflow']+=int(((raw<lim.min)|(raw>lim.max)).sum())
                stats['elements']+=int(value.size)
                fp32_input=(converted-128)/256 if wrapped else converted
                predictions.append(cpu.run(None,{cpu.get_inputs()[0].name:fp32_input})[0].reshape(42))
                if i%100==0:print(name,'FP32 input control',i,flush=True)
            values=np.stack(predictions);cache[key]=(values,stats)
        else:values,stats=cache[key]
        outputs=np.load(args.evaluation/(name+'-'+cohort+'.npz'),allow_pickle=False)
        outdesc=entry['tensors']['outputs'][0]
        emulated,_=output_quantization(values,outdesc['dtype'],outdesc['scale'],outdesc['zero_point'])
        full,pred,adjusted,quantized=[decoded(v,rows) for v in [outputs['fp32'],outputs['npu'],values,emulated]]
        item=dict(input_conversion=stats,
                  input_real_range_outside_fraction=stats['outside_real_range']/stats['elements'],
                  input_rounded_codes_actually_clipped_fraction=stats['rounded_code_overflow']/stats['elements'],
                  input_only_fp32_vs_unmodified_fp32=comparison(adjusted,full,scales),
                  npu_vs_input_adjusted_fp32=comparison(pred,adjusted,scales),
                  npu_vs_input_and_output_only_fp32=comparison(pred,quantized,scales))
        result['models'][name]=item
        np.savez_compressed(args.out/(name+'-input-adjusted-fp32.npz'),input_adjusted_fp32=values,input_and_output_only=emulated)
        (args.out/'results.json').write_text(json.dumps(result,indent=2)+'\n')
        print(name,json.dumps({k:v['mean_px'] for k,v in item.items() if isinstance(v,dict) and 'mean_px' in v}),flush=True)
    return 0


if __name__=='__main__':raise SystemExit(main())
