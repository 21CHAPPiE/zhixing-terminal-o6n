#!/usr/bin/env python3
"""Prepare a portable x86 Builder candidate, without executing any compiler.

Only existing official cfg fields are changed. Higher precision needs SDK
verification; this script does not claim that RGB32 calibration fixes accuracy.
"""
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import shutil

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--hub',type=Path,
        default=Path(os.environ['CIX_MODEL_HUB']) if os.environ.get('CIX_MODEL_HUB') else None,
        help='official CIX Model Hub checkout (or env CIX_MODEL_HUB)')
    args=parser.parse_args()
    if args.hub is None:parser.error('--hub or CIX_MODEL_HUB is required')
    hub=args.hub
    cache=ROOT/'.cache/vision-npu-phase-e';target=cache/'x86-handoff'
    model=ROOT/'.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx'
    original=hub/'models/ComputeVision/Pose_Estimation/onnx_handpose/cfg/handpose_build.cfg'
    files=[(model,target/'model'/model.name),
           (cache/'candidate-calibration-rgb32.npy',target/'datasets/calibration_rgb32.npy'),
           (original,target/'cfg/original_official.cfg')]
    for name in ['LICENSE','EULA.md']:
        if (hub/name).is_file():files.append((hub/name,target/'licenses'/name))
    hand=hub/'models/ComputeVision/Pose_Estimation/onnx_handpose'
    files.append((hand/'ReadMe.md',target/'UPSTREAM-MODEL-README.md'))
    for path in (hand/'model').glob('LICENSE*'):
        files.append((path,target/'licenses'/('model-'+path.name)))
    for source,destination in files:
        destination.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,destination)
    cfg=configparser.ConfigParser();cfg.read(original)
    cfg['Optimizer']['calibration_data']='datasets/calibration_rgb32.npy'
    cfg['GBuilder']['outputs']='handpose_rgb32_candidate.cix'
    with (target/'cfg/candidate.cfg').open('w') as f:cfg.write(f)
    readme='''# Uncompiled handpose candidate\n\nRequires an independent Linux x86_64 / Python 3.10 host with the matching official CixBuilder (Radxa 25 Q3 example: 6.1.3407.2). Do not install its x86 wheel on this ARM64 board.\n\nFrom this directory run `cixbuild cfg/candidate.cfg` on that host, retain the compiler/quantizer reports, and return the separately named artifact for held-out evaluation. No compiler was run by this preparation script.\n\nThe candidate cfg changes only calibration_data and output filename. It does not invent a higher-output-precision option. The current INT8 output range problem may require an SDK-supported mixed precision/output configuration.\n\nRGB32 is a pipeline/calibration candidate extracted from the public test video, not an independent representative deployment corpus. That video cannot serve as an independent accuracy test after calibrating on it. Obtain separately labeled calibration/validation recordings before production acceptance. Original ONNX source, license and compiler compatibility remain applicable.\n'''
    (target/'README.md').write_text(readme)
    manifest={str(p.relative_to(target)):dict(bytes=p.stat().st_size,sha256=hashlib.file_digest(p.open('rb'),'sha256').hexdigest()) for p in target.rglob('*') if p.is_file() and p.name!='manifest.json'}
    (target/'manifest.json').write_text(json.dumps(dict(compiled=False,files=manifest),indent=2)+'\n')
    print(target, 'prepared, NOT compiled')


if __name__=='__main__':main()
