#!/usr/bin/env python3
"""Fail closed before any T1 NPU compilation/integration can be proposed."""
import argparse
import json
import math
from pathlib import Path


def check(data):
    metrics=data.get('comparison',{});threshold=data.get('gate',{}).get('thresholds',{})
    failures=[]
    if not metrics.get('matched_hands'):failures.append('no matched observations')
    for key,limit in [('mean_px',.1),('p95_px',.5),('max_px',1.)]:
        value=metrics.get(key)
        if (not isinstance(value,(int,float)) or not math.isfinite(value) or
                threshold.get(key)!=limit or value>limit):failures.append(key)
    for key in ['handedness_agreement','svm_raw_agreement']:
        if metrics.get(key)!=1.:failures.append(key)
    if metrics.get('frame_count_mismatch')!=0:failures.append('hand count mismatch')
    if metrics.get('events_equal') is not True:failures.append('temporal event differences')
    if data.get('gate',{}).get('strict_graph_only_provenance') is not True:failures.append('graph omits required calculator implementation details')
    if data.get('full_protocol_events_validated') is not True:failures.append('full downstream gesture protocol sequence not validated')
    return failures


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('evidence');args=ap.parse_args()
    failures=check(json.loads(Path(args.evidence).read_text()))
    print(json.dumps(dict(passed=not failures,T1_5_allowed=not failures,failures=failures),ensure_ascii=False,indent=2))
    return 2 if failures else 0


if __name__=='__main__':raise SystemExit(main())
