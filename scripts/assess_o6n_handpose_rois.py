#!/usr/bin/env python3
"""Bounded ROI ablation on 24 public frames; not a new accuracy benchmark."""
import json
from pathlib import Path
import sys
import time
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
from benchmark_o6n_vision import make_engine, summary
from vision_npu.handpose import CixHandPose


def main():
    out=ROOT/'.cache/vision-npu'
    ref=json.loads((out/'mediapipe-video.json').read_text())
    cap=cv2.VideoCapture(ref['video'])
    cpu=make_engine('handpose','cpu');npu=make_engine('handpose','npu')
    ca,na=CixHandPose(cpu),CixHandPose(npu)
    rows=[]
    try:
        for index in np.linspace(0,len(ref['runs'][0]['frames'])-1,24,dtype=int):
            cap.set(cv2.CAP_PROP_POS_FRAMES,int(index));ok,image=cap.read()
            if not ok:raise RuntimeError('Cannot decode ablation frame')
            for hand in ref['runs'][0]['frames'][int(index)]['hands']:
                original=np.asarray(hand['roi'],dtype=float)
                for factor in (0,1.25,1.5,2.0):
                    roi=original.copy()
                    if factor:
                        center=(roi[:2]+roi[2:])/2
                        size=max(roi[2:]-roi[:2])*factor
                        roi=np.r_[center-size/2,center+size/2]
                    a=ca.infer(image,roi,hand['handness']);b=na.infer(image,roi,hand['handness'])
                    errors=np.linalg.norm(a.landmarks[:,:2]-b.landmarks[:,:2],axis=1)
                    x1,y1,x2,y2=b.roi
                    bn=(b.landmarks[:,:2]-(x1,y1))/(x2-x1,y2-y1)
                    rows.append(dict(frame=int(index),handness=hand['handness'],square_factor=factor,
                                     error_px=float(errors.mean()),
                                     saturated_coordinates=int(np.isclose(bn,127/162.62403869628906,atol=1e-6).sum()),
                                     npu_vs_mp_error_px=float(np.mean(np.linalg.norm(b.landmarks[:,:2]-np.asarray(hand['points'])[:,:2],axis=1)))))
    finally:
        cap.release();cpu.close();npu.close()
    result=dict(note='Single pass, 24 selected frames, same-model quantization/ROI check. No human GT. Clipping at image boundary retained.',
                rows=rows,summary={str(f):dict(error_px=summary([r['error_px'] for r in rows if r['square_factor']==f]),
                  saturation=sum(r['saturated_coordinates'] for r in rows if r['square_factor']==f),
                  npu_mp_error_px=summary([r['npu_vs_mp_error_px'] for r in rows if r['square_factor']==f])) for f in (0,1.25,1.5,2.0)})
    (out/'roi-ablation.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result['summary'],indent=2))


if __name__=='__main__':main()
