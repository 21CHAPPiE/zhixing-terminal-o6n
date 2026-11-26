#!/usr/bin/env python3
"""Frozen-ROI handpose re-quantization diagnostics; never emits Actions.

Primary cohort is S1 BGR/CUBIC. Historical RGB cohorts are explicitly controls,
not examples of the training color convention. All PCK/SVM numbers measure model
consistency, not accuracy against human labels. Output-only quantization and the
remaining model discrepancy are separate comparisons, not additive error terms.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.phase14_handpose_experiment import comparison, make_session
from vision_npu.handpose import decode_landmarks
from vision_npu.noe import NoeEngine, process_evidence
from gesture_dataset.svm_classifier import load_gesture_model
from gesture_dataset.learned_runtime import resolve_learned_model_path
import re
from pathlib import PurePosixPath


def verify_result_manifest(directory):
    directory=Path(directory)
    if any(p.is_symlink() for p in directory.rglob('*')):
        raise ValueError('Result tree contains symlinks; refuse to follow them')
    manifest=json.loads((directory/'MANIFEST.json').read_text())
    entries=manifest.get('files',manifest) if isinstance(manifest,dict) else manifest
    if isinstance(entries,dict):
        entries=[dict(path=k,sha256=v,bytes=None) if isinstance(v,str) else dict(v,path=k) for k,v in entries.items()]
    if not isinstance(entries,list) or not entries:
        raise ValueError('Missing/empty result manifest file list')
    seen=set();verified=[]
    for row in entries:
        name=row.get('path') or row.get('file') or row.get('name')
        if not isinstance(name,str) or not name or '\\' in name or '\n' in name or '\r' in name:
            raise ValueError('Unsafe result path')
        relative=PurePosixPath(name)
        if relative.is_absolute() or '..' in relative.parts or str(relative) in ('.','') or str(relative) in seen:
            raise ValueError('Unsafe/duplicate result path '+name)
        seen.add(str(relative));path=directory.joinpath(*relative.parts)
        want=row.get('sha256','')
        if not isinstance(want,str) or not re.fullmatch('[0-9a-fA-F]{64}',want):
            raise ValueError('Missing SHA256 for '+name)
        if not path.is_file():raise FileNotFoundError(path)
        size=row.get('bytes',row.get('size'))
        if size is not None and path.stat().st_size!=int(size):raise ValueError('Size mismatch '+name)
        digest=hashlib.sha256()
        with path.open('rb') as stream:
            for data in iter(lambda:stream.read(1024*1024),b''):digest.update(data)
        if digest.hexdigest()!=want.lower():raise ValueError('SHA256 mismatch '+name)
        verified.append(dict(path=name,sha256=digest.hexdigest(),bytes=path.stat().st_size))
    unlisted=[str(p.relative_to(directory)) for p in directory.rglob('*') if p.is_file()
              and str(p.relative_to(directory)) not in seen and p.name not in ('MANIFEST.json','DONE')]
    return dict(verified=verified,unlisted=unlisted,listed_files_verified=True,
                manifest_sha256=hashlib.sha256((directory/'MANIFEST.json').read_bytes()).hexdigest())


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def output_quantization(values, dtype, scale, zero_point):
    """Emulate ONLY final tensor conversion using actual libnoe descriptors."""
    dtype = np.dtype(dtype)
    values = np.asarray(values, dtype=np.float64)
    if not np.isfinite(values).all() or not np.isfinite(scale) or scale <= 0:
        raise ValueError('Invalid quantization input/descriptor')
    if not np.issubdtype(dtype, np.integer):
        return values.astype(dtype).astype(np.float32), None
    limits = np.iinfo(dtype)
    codes = np.clip(np.rint(values * scale - zero_point), limits.min, limits.max).astype(dtype)
    return ((codes.astype(np.float64) + zero_point) / scale).astype(np.float32), codes


def verify_codes(values, codes, scale, zero_point):
    reconstructed = np.rint(np.asarray(values, dtype=np.float64) * scale - zero_point)
    if not np.array_equal(reconstructed, codes):
        raise ValueError('Raw output codes disagree with libnoe dequantization')


def input_range_gate(value, low, high, diagnostic=False):
    passed = bool(value.min() >= low - 1e-5 and value.max() <= high + 1e-5)
    if not passed and not diagnostic:
        raise ValueError('Input outside compiled range; refusing silent input clipping')
    return passed  # Explicit diagnosis must retain FAIL, never convert it to PASS.


def frozen_cohorts(baseline):
    result = {}
    reference = json.loads((ROOT / '.cache/vision-npu/mediapipe-video.json').read_text())
    old = [(f, h) for f in reference['runs'][0]['frames'] for h in f['hands']]
    meta = json.loads((baseline / 'phase12-input-metadata.json').read_text())
    rows = []
    if len(meta['rows']) != len(old):
        raise ValueError('Historical cohort alignment changed')
    for row, (frame, hand) in zip(meta['rows'], old):
        if row['frame'] != frame['frame'] or row['handness'] != hand['handness']:
            raise ValueError('Historical observation order changed')
        points = np.asarray(hand['points'])[:, :2]
        rows.append(dict(row, hand_scale=float(np.ptp(points, axis=0).max()), mp_points=points))
    result['phase12_rgb_control'] = (baseline / 'phase12-rgb-inputs.npy', rows)
    for name, folder in [('S1_rgb_control', 'S1'), ('S1_bgr_primary', 'S1-bgr01')]:
        path = ROOT / '.cache/vision-npu-phase14' / folder
        source = json.loads((path / 'results.json').read_text())
        points = np.load(path / 'predictions.npz', allow_pickle=False)['points'][:, 0]
        result[name] = (path / 'cix-inputs.npy', [dict(row, mp_points=p) for row, p in zip(source['rows'], points)])
    return result


def prepare_references(out, cohorts):
    original = ROOT / '.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx'
    wrapped = ROOT / '.cache/vision-npu-phase14-t1/handpose-recovery/payload/model/handpose_bgr_raw.onnx'
    cpu = make_session(original)
    wrapper = make_session(wrapped)
    refs = {}
    for name, (path, rows) in cohorts.items():
        data = np.load(path, mmap_mode='r', allow_pickle=False)
        if len(data) != len(rows):
            raise ValueError('Input/ROI count mismatch')
        normal, training, wrapper_errors = [], [], []
        for index, tensor in enumerate(data):
            value = np.ascontiguousarray(tensor[None])
            raw = np.rint(value * 255).astype(np.float32)
            normal.append(cpu.run(None, {cpu.get_inputs()[0].name: value})[0].reshape(42))
            training.append(cpu.run(None, {cpu.get_inputs()[0].name: (raw - 128) / 256})[0].reshape(42))
            if index % 20 == 0:
                candidate = wrapper.run(None, {wrapper.get_inputs()[0].name: raw})[0].reshape(42)
                wrapper_errors.append(float(np.max(np.abs(candidate - training[-1]))))
        refs[name] = dict(plain=np.stack(normal), training=np.stack(training))
        np.savez_compressed(out / (name + '-fp32.npz'), **refs[name])
        check = dict(input_sha256=sha(path), observations=len(rows), original_onnx_sha256=sha(original),
                     wrapper_onnx_sha256=sha(wrapped), wrapper_check_samples=len(wrapper_errors),
                     wrapper_max_abs=max(wrapper_errors), provider='CPUExecutionProvider',
                     wrapper_equivalence_passed=max(wrapper_errors) <= 1e-5)
        (out / (name + '-reference.json')).write_text(json.dumps(check, indent=2) + '\n')
        if not check['wrapper_equivalence_passed']:
            raise ValueError('Wrapper FP32 equivalence failed; refuse NPU attribution')
        print('FP32 reference', name, len(rows), flush=True)
    return refs


def load_references(cache, cohorts):
    # Reuse actual FP32 runs only after sealing/validating their file hashes.
    verify_result_manifest(cache)
    original = ROOT / '.tools/vision-npu/models/handpose/handpose_resnet50_size256.onnx'
    refs = {}
    for name, (path, rows) in cohorts.items():
        metadata = json.loads((cache / (name + '-reference.json')).read_text())
        if (metadata['input_sha256'] != sha(path) or metadata['original_onnx_sha256'] != sha(original)
                or metadata.get('wrapper_equivalence_passed') is not True or metadata['observations'] != len(rows)):
            raise ValueError('FP32 reference provenance mismatch: ' + name)
        with np.load(cache / (name + '-fp32.npz'), allow_pickle=False) as arrays:
            refs[name] = {key: arrays[key].copy() for key in ['plain', 'training']}
        if any(a.shape != (len(rows), 42) or not np.isfinite(a).all() for a in refs[name].values()):
            raise ValueError('Invalid FP32 reference arrays')
    return refs


def decoded(values, rows):
    return np.stack([decode_landmarks(value, row['roi'])[:, :2] for value, row in zip(values, rows)])


def evaluate_model(model, variant, out, cohorts, refs, classifier, measure_input_clipping=False):
    wrapped = variant.startswith(('v2_', 'v3_', 'v4_'))
    entry = dict(model_sha256=sha(model), variant=variant, wrapped_training_normalization=wrapped,
                 primary_cohort='S1_bgr_primary', cohorts={}, input_range_gate_passed=True,
                 input_clipping_diagnostic_explicitly_enabled=measure_input_clipping)
    with NoeEngine(model, capture_raw=True) as engine:
        entry.update(tensors=engine.tensor_metadata, load_ms=engine.load_ms, process=process_evidence())
        if len(engine.inputs) != 1 or len(engine.outputs) != 1:
            raise ValueError('Expected handpose one-input/one-output contract')
        desc, dtype = engine.outputs[0]
        for name, (path, rows) in cohorts.items():
            data = np.load(path, mmap_mode='r', allow_pickle=False)
            predictions, codes, timings = [], [], []
            input_stats = dict(elements=0, outside_low=0, outside_high=0, code_low=0, code_high=0,
                               observed_min=None, observed_max=None, real_range=None)
            for tensor in data:
                value = np.ascontiguousarray(tensor[None])
                if wrapped:
                    value = np.rint(value * 255).astype(np.float32)
                indesc, intype = engine.inputs[0]
                if np.issubdtype(intype, np.integer):
                    lim = np.iinfo(intype)
                    low, high = (lim.min + indesc.zero_point) / indesc.scale, (lim.max + indesc.zero_point) / indesc.scale
                    passed = input_range_gate(value, low, high, measure_input_clipping)
                    entry['input_range_gate_passed'] = entry['input_range_gate_passed'] and passed
                    _, input_codes = output_quantization(value, intype, indesc.scale, indesc.zero_point)
                    input_stats['elements'] += int(value.size)
                    input_stats['outside_low'] += int((value < low).sum())
                    input_stats['outside_high'] += int((value > high).sum())
                    input_stats['code_low'] += int((input_codes == lim.min).sum())
                    input_stats['code_high'] += int((input_codes == lim.max).sum())
                    input_stats['real_range'] = [float(low), float(high)]
                    input_stats['observed_min'] = min(float(value.min()), input_stats['observed_min']) if input_stats['observed_min'] is not None else float(value.min())
                    input_stats['observed_max'] = max(float(value.max()), input_stats['observed_max']) if input_stats['observed_max'] is not None else float(value.max())
                start = time.perf_counter()
                prediction = engine.forward([value])[0]
                timings.append((time.perf_counter() - start) * 1000)
                if prediction.size != 42:
                    raise ValueError('Expected 21 XY output, no remapping permitted')
                predictions.append(prediction)
                codes.append(np.frombuffer(engine.last_raw_outputs[0], dtype=dtype).copy())
            prediction, q = np.stack(predictions), np.stack(codes)
            fp32 = refs[name]['training' if wrapped else 'plain']
            emulated, _ = output_quantization(fp32, dtype, desc.scale, desc.zero_point)
            if np.issubdtype(dtype, np.integer):
                verify_codes(prediction, q, desc.scale, desc.zero_point)
                lim = np.iinfo(dtype)
                lo, hi = (lim.min + desc.zero_point) / desc.scale, (lim.max + desc.zero_point) / desc.scale
                saturation = dict(coordinates=int(q.size), low=int((q == lim.min).sum()), high=int((q == lim.max).sum()),
                    high_fraction=float((q == lim.max).mean()), low_fraction=float((q == lim.min).mean()),
                    fp32_outside_fraction=float(((fp32 < lo) | (fp32 > hi)).mean()), real_range=[float(lo), float(hi)])
            else:
                saturation = dict(dtype=str(dtype), quantized=False, real_range=None, high_fraction=None)
            pixels = {'npu': decoded(prediction, rows), 'fp32': decoded(fp32, rows),
                      'output_only': decoded(emulated, rows), 'mediapipe': np.stack([r['mp_points'] for r in rows])}
            scales = np.array([r['hand_scale'] for r in rows])
            labels = {k: [classifier.predict(np.column_stack([p, np.zeros(21)]), r['handness']).label
                          for p, r in zip(points, rows)] for k, points in pixels.items()}
            groups = {}
            for group, mask in [('all', np.ones(len(rows), dtype=bool)),
                                ('handness_0', np.array([r['handness'] == 0 for r in rows])),
                                ('handness_1', np.array([r['handness'] == 1 for r in rows]))]:
                if not mask.any():
                    continue
                groups[group] = {}
                for a, b in [('npu', 'fp32'), ('output_only', 'fp32'), ('npu', 'output_only'), ('npu', 'mediapipe')]:
                    item = comparison(pixels[a][mask], pixels[b][mask], scales[mask])
                    item['svm_label_agreement'] = float(np.mean(np.array(labels[a], dtype=object)[mask] == np.array(labels[b], dtype=object)[mask]))
                    groups[group][a + '_vs_' + b] = item
            np.savez_compressed(out / (variant + '-' + name + '.npz'), npu=prediction, fp32=fp32,
                                output_only=emulated, raw_codes=q)
            input_stats['outside_fraction'] = (input_stats['outside_low'] + input_stats['outside_high']) / input_stats['elements'] if input_stats['elements'] else None
            entry['cohorts'][name] = dict(input_sha256=sha(path), observations=len(rows), saturation=saturation,
                input_quantization=input_stats,
                groups=groups, p50_ms=float(np.median(timings)), p95_ms=float(np.percentile(timings, 95)),
                convention=('raw channel values; graph (x-128)/256' if wrapped else 'channel values /255'),
                color='BGR/CUBIC (primary)' if name == 'S1_bgr_primary' else 'RGB historical control; not training color convention')
            print(variant, name, 'mean_px', groups['all']['npu_vs_fp32']['mean_px'],
                  'high_fraction', saturation['high_fraction'], flush=True)
    return entry


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--results', type=Path, help='SHA-verified returned recovery outbox')
    ap.add_argument('--baseline-only', action='store_true', help='Evaluate official baseline while recovery compilation runs')
    ap.add_argument('--reference-cache', type=Path, help='Previously run and manifest-sealed FP32 references')
    ap.add_argument('--measure-input-clipping', action='store_true',
                    help='Explicit shadow diagnosis only: measure out-of-range input clipping; strict input gate remains failed')
    ap.add_argument('--variants', nargs='+', default=['v1_calibration', 'v2_training_normalization', 'v3_w8_channel', 'v4_a16w8'],
                    choices=['v1_calibration', 'v2_training_normalization', 'v3_w8_channel', 'v4_a16w8'])
    ap.add_argument('--v0-baseline', type=Path, default=ROOT / '.cache/vision-npu-phase14-t1/handpose-recovery/v0-npu-validation')
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    if not args.baseline_only and args.results is None:
        ap.error('--results required unless --baseline-only')
    proof = verify_result_manifest(args.results) if args.results else None
    baseline = json.loads((args.v0_baseline / 'results.json').read_text())
    if baseline.get('v0_reproduction_passed') is not True:
        raise ValueError('v0 reproduction gate must pass first')
    args.out.mkdir(parents=True, exist_ok=False)
    if proof:
        (args.out / 'manifest-verification.json').write_text(json.dumps(proof, indent=2) + '\n')
    cv2.setNumThreads(1)
    cohorts = frozen_cohorts(args.v0_baseline)
    refs = load_references(args.reference_cache, cohorts) if args.reference_cache else prepare_references(args.out, cohorts)
    classifier = load_gesture_model(resolve_learned_model_path())
    result = dict(real_npu=True, shadow_only=True, production_allowed=False, business_actions=0,
                  independent_videos=1, accuracy_ground_truth=False, variants={},
                  note='Consistency only. Historical 7.456% uses phase12_rgb_control; compare rates only within same cohort. Error norms are not additive.')
    official = ROOT / '.tools/vision-npu/models/handpose/handpose_resnet50_size256.cix'
    result['variants']['v0_official'] = evaluate_model(official, 'v0_official', args.out, cohorts, refs, classifier, args.measure_input_clipping)
    (args.out / 'results.json').write_text(json.dumps(result, indent=2) + '\n')
    if args.baseline_only:
        return 0
    for name in args.variants:
        folder = args.results / name
        record = json.loads((folder / 'result.json').read_text()) if (folder / 'result.json').exists() else {}
        if not record.get('passed'):
            result['variants'][name] = dict(executed=False, compiler_result=record, reason='Compile failed/timed out/missing result; not evaluated on NPU')
        else:
            candidates = [folder / path for path, digest in record.get('outputs', {}).items()
                          if path.endswith('.cix') and (folder / path).is_file() and sha(folder / path) == digest]
            if len(candidates) != 1:
                raise ValueError('Expected exactly one hash-verified CIX for ' + name)
            result['variants'][name] = evaluate_model(candidates[0], name, args.out, cohorts, refs, classifier, args.measure_input_clipping)
            result['variants'][name]['compiler_result'] = record
        (args.out / 'results.json').write_text(json.dumps(result, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
