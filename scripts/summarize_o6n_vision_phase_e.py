#!/usr/bin/env python3
"""Phase E measured summary. Agreement matrices are explicitly not accuracy."""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import sys
import numpy as np

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'src'))
from vision_npu.profiling import stats
OUT=ROOT/'.cache/vision-npu-phase-e'


def compare(reference,candidate):
    errors=[];raw=stable=side=count=0;frame_count_mismatch=0
    labels=['fist','index_curl','none','ok','open_palm','pinch','thumb_up','victory']
    matrix=np.zeros((8,8),dtype=int);motion_ref=[];motion_new=[]
    last_a={};last_b={};residual_motion=[]
    for af,bf in zip(reference['frames'],candidate['frames']):
        if len(af['hands'])!=len(bf['hands']):frame_count_mismatch+=1
        for a,b in zip(af['hands'],bf['hands']):
            av,bv=np.asarray(a['points']),np.asarray(b['points'])
            errors.extend(np.linalg.norm(av[:,:2]-bv[:,:2],axis=1))
            raw+=a['raw_label']==b['raw_label'];stable+=a['stable_label']==b['stable_label']
            side+=a['handness']==b['handness'];count+=1
            matrix[labels.index(a['raw_label']),labels.index(b['raw_label'])]+=1
            hand=a['handness']
            if hand in last_a and af['frame']-last_a[hand][0]==1:
                da=av[:,:2]-last_a[hand][1];db=bv[:,:2]-last_b[hand][1]
                motion_ref.extend(np.linalg.norm(da,axis=1));motion_new.extend(np.linalg.norm(db,axis=1))
                residual_motion.extend(np.linalg.norm(db-da,axis=1))
            last_a[hand]=(af['frame'],av[:,:2]);last_b[hand]=(bf['frame'],bv[:,:2])
    return dict(hand_observations=count,frame_count_mismatch=frame_count_mismatch,point_error_px=stats(errors),
                raw_agreement=raw/count,stable_agreement=stable/count,handness_inherited_agreement=side/count,
                raw_agreement_matrix=matrix.tolist(),matrix_labels=labels,
                matrix_axes='rows=CPU reference predictions, columns=candidate predictions; NOT human truth',
                reference_motion_step_px=stats(motion_ref),candidate_motion_step_px=stats(motion_new),
                residual_motion_vs_reference_px=stats(residual_motion),
                jitter_note='Motion-containing clip, not a stationary-hand jitter experiment')


def main():
    profiles={};csvrows=[]
    for name in ['cpu-baseline','cpu-xnn2','cpu-xnn4','cpu-tuned-confirmation','hybrid-baseline']:
        p=OUT/name/'results.json'
        if not p.exists():continue
        data=json.loads(p.read_text());stages=defaultdict(list);native=defaultdict(list)
        for r in data['runs']:
            for f in r['frames']:
                m=f['stages_ms'];exclusive=['decode','color_resize','mediapipe_graph','tracking_assign','history','svm','smoothing_gate',
                          'roi_crop_color_resize_normalize','npu_total','coordinate_restore']
                remaining=m['total']-sum(m.get(k,0) for k in exclusive)
                stages['python_landmark_map_and_other'].append(remaining)
                for k,v in m.items():stages[k].append(v)
                csvrows.append(dict(mode=name,repeat=r['repeat'],frame=f['frame'],**m))
            for path in (OUT/name/f'run-{r["repeat"]}').glob('trace-*.binarypb'):
                from vision_npu.profiling import read_mediapipe_trace
                for e in read_mediapipe_trace(path):native[e['node']].append(e['duration_ms'])
        profiles[name]=dict(stages_ms={k:stats(v) for k,v in stages.items()},
            native_calculators_ms={k:stats(v) for k,v in native.items()},
            fps=[r['fps'] for r in data['runs']],process_cpu_percent=[r['process_cpu_percent'] for r in data['runs']],
            peak_rss_mib=max(r['peak_rss_mib'] for r in data['runs']),
            construct_ms=[r['model_construct_ms'] for r in data['runs']],unique_videos=1,
            repeat_count=len(data['runs']),frame_count_per_repeat=len(data['runs'][0]['frames']))
    baseline=json.loads((OUT/'cpu-baseline/results.json').read_text())['runs'][0]
    comparisons={}
    for name in profiles:
        if name=='cpu-baseline':continue
        data=json.loads((OUT/name/'results.json').read_text())
        comparisons[name]=[compare(baseline,r) for r in data['runs']]
    browsers={}
    for name in ['browser-baseline','browser-tuned']:
        p=OUT/name/'browser-timing.json'
        if p.exists():
            d=json.loads(p.read_text());browsers[name]=dict(clock_uncertainty_ms=d['clock_uncertainty_ms'],
                stages_ms={k:stats([r[k] for r in d['records']]) for k in ['ws_receive_ms','vue_dom_ms','dom_to_frame_boundary_ms',
                      'file_to_dom_ms','file_to_frame_boundary_ms','file_inference_and_payload_ms']},
                samples=len(d['records']),control_enabled=False,physical_display=False)
    diagnoses=json.loads((OUT/'three-way.json').read_text())
    result=dict(profiles=profiles,comparisons=comparisons,browser=browsers,three_way=diagnoses['summary'],
        calibration=diagnoses['calibration'],origins=diagnoses['origins'],
        ground_truth_metrics=dict(keypoint_error=None,pck=None,eight_class_accuracy=None,human_confusion_matrix=None,
                                  reason='No independent labeled RGB/video matching these predictions; existing labeled keypoint NPZ cannot be input to image networks.'),
        note='One unique 325-frame video. Repeats measure performance variability, not additional independent accuracy samples.')
    for backend in ['cpu','npu']:
        p=OUT/f'lifecycle-{backend}.json'
        if p.exists():result['lifecycle_'+backend]=json.loads(p.read_text())
    columns=sorted(set(k for row in csvrows for k in row))
    with (OUT/'pipeline-stages.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=columns);writer.writeheader();writer.writerows(csvrows)
    (OUT/'summary.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:{'fps':v['fps'],'total':v['stages_ms']['total'],'cpu':v['process_cpu_percent']} for k,v in profiles.items()},indent=2))


if __name__=='__main__':main()
