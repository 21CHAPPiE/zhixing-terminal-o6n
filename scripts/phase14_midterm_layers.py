#!/usr/bin/env python3
"""Read frozen Optimizer IRs on v100; export registered intermediate outputs.

Source: 中期辅导专家建议. No quantization, compilation or production changes.
Run with the existing Builder Python environment. Every float/quant pair receives
the same saved input, and tensor names are checked before comparison.
"""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import torch
from AIPUBuilder.Optimizer.framework import PyGraph, QuantizeGraph
from AIPUBuilder.Optimizer import ops  # registers the installed operators
from AIPUBuilder.Optimizer.utils import dtype2range, is_float, linear_dequantize


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def array(tensor):
    return tensor.detach().cpu().numpy().astype(np.float64)


def measure(f, q, tensor):
    d = array(linear_dequantize(tensor.betensor, tensor.scale, tensor.zerop, tensor.key_axis))
    if f.shape != d.shape:
        raise ValueError('Tensor shape mismatch: ' + tensor.name)
    fn, dn = np.linalg.norm(f.ravel()), np.linalg.norm(d.ravel())
    row = dict(float_min=float(f.min()), float_max=float(f.max()),
               float_p999=float(np.percentile(f, 99.9)),
               float_abs_p999=float(np.percentile(np.abs(f), 99.9)),
               float_norm=float(fn), quant_norm=float(dn),
               cosine=None if fn == 0 or dn == 0 else float(f.ravel() @ d.ravel() / (fn * dn)),
               relative_l2=None if fn == 0 else float(np.linalg.norm((d-f).ravel())/fn),
               mse=float(np.mean((d-f)**2)), elements=int(f.size),
               degenerate=bool(fn == 0 or dn == 0), dtype=str(tensor.dtype))
    if not is_float(tensor.dtype):
        qlo, qhi = dtype2range(tensor.dtype)
        # Tensor scale/zero point are scalar for these activation outputs. Fail
        # explicitly if a later model requires per-axis range broadcasting.
        scale, zp = array(tensor.scale), array(tensor.zerop)
        if scale.size != 1 or zp.size != 1:
            raise ValueError('Per-axis activation range requires explicit broadcasting')
        lo, hi = float((qlo+zp.item())/scale.item()), float((qhi+zp.item())/scale.item())
        outside = (f < lo) | (f > hi)
        rounded = np.rint(f * scale.item() - zp.item())
        clipped = (rounded < qlo) | (rounded > qhi)
        row.update(representable_min=lo, representable_max=hi,
                   outside_count=int(outside.sum()), outside_fraction=float(outside.mean()),
                   reference_round_clip_count=int(clipped.sum()),
                   reference_round_clip_fraction=float(clipped.mean()),
                   quant_at_min_fraction=float((q == qlo).mean()),
                   quant_at_max_fraction=float((q == qhi).mean()))
    return row, d


def analyze(args, name, source=None, wrapped=False):
    if args.float_txt:
        old=args.old
        float_txt,float_bin=args.float_txt,args.float_bin
        quant_txt,quant_bin=args.quant_txt,args.quant_bin
        data,label=args.data,args.label
        compiled_bin=None
    else:
        old = args.old/'runs'/name
        rec = args.recovery/'compile-runs'/source/'out/internal'
        stem = 'handpose_resnet50_size256'
        float_txt, float_bin = rec/(stem+'_s.txt'), rec/(stem+'_s.bin')
        quant_txt, quant_bin = old/'out'/(stem+'_o.txt'), old/'out'/(stem+'_o.bin')
        data = args.old/'data'/('eval_raw_bgr.npy' if wrapped else 'eval_bgr01.npy')
        label = args.old/'data'/('label_training_fp32.npy' if wrapped else 'label_plain_fp32.npy')
        compiled_bin=rec/(stem+'_quant.bin') if name in ['L1_v1','L2_v2','L3_v3'] else None
    x=np.load(data)
    labels=np.load(label) if label else None
    count = min(len(x), args.samples)
    fg = PyGraph.parse(str(float_txt), str(float_bin))
    qg = PyGraph.parse(str(quant_txt), str(quant_bin))
    QuantizeGraph.deduce_quantization_infos(qg)
    fg.enable_fit_dtype(); qg.enable_fit_dtype()
    f_nodes, q_nodes = {n.name:n for n in fg.nodes}, {n.name:n for n in qg.nodes}
    # Explicitly register every existing matched node output for observation.
    registry = [(n, q_nodes[n.name]) for n in fg.nodes if n.name in q_nodes]
    unmatched=[dict(name=n.name,type=str(n.type)) for n in fg.nodes if n.name not in q_nodes]
    if any(n['type'] != 'OpType.Constant' for n in unmatched):
        raise ValueError('Unmatched non-constant float nodes: '+str(unmatched))
    out = args.out/name
    out.mkdir(parents=True, exist_ok=False)
    records, endpoint, reference_errors, input_code_mismatches = [], [], [], []
    reference_errors_by_output=[[] for _ in fg.output_tensors]
    reference_equivalent_by_output=[True for _ in fg.output_tensors]
    float_endpoints=[]
    pooled={}
    dump_audit = []
    for kind in ['float32', 'quant']:
        input_node=qg.input_tensors[0].pnode.name
        matches = list((old/'opt_dump'/kind).glob('*_[[]'+input_node+']_o0_*.npy'))
        if len(matches) == 1:
            saved = np.load(matches[0])
            expected = x[-1:]
            if kind == 'quant':
                t=qg.input_tensors[0]; lo,hi=dtype2range(t.dtype)
                expected=np.clip(np.rint(expected.astype(np.float64)*array(t.scale).item()-array(t.zerop).item()),lo,hi)
            dump_audit.append(dict(kind=kind,path=str(matches[0]),shape=list(saved.shape),
                                   max_abs=float(np.max(np.abs(saved-expected))),
                                   input_sha256=sha(data)))
    for i in range(count):
        fg.current_batch_size=qg.current_batch_size=1
        fg.current_batch_idx=qg.current_batch_idx=i
        # Both graphs see precisely the same canonical float32 input tensor.
        value=np.ascontiguousarray(x[i:i+1])
        fg.forward([value], keep_tensors=True)
        qg.forward([value], keep_tensors=True)
        input_tensor=qg.input_tensors[0]
        if not is_float(input_tensor.dtype):
            qlo,qhi=dtype2range(input_tensor.dtype)
            host_codes=np.clip(np.rint(value.astype(np.float64)*array(input_tensor.scale).item()
                                      -array(input_tensor.zerop).item()),qlo,qhi)
            input_code_mismatches.append(int(np.count_nonzero(host_codes-array(input_tensor.betensor))))
        if labels is not None:
            reference=np.asarray(labels[i]).reshape(-1)
            predictions=[array(t.betensor).reshape(-1) for t in fg.output_tensors]
            if sum(v.size for v in predictions) != reference.size:
                raise ValueError('Reference must concatenate ALL graph outputs in explicit mapped order')
            offset=0
            for oi,pred in enumerate(predictions):
                error=float(np.max(np.abs(pred-reference[offset:offset+pred.size])))
                reference_errors_by_output[oi].append(error)
                reference_equivalent_by_output[oi]=reference_equivalent_by_output[oi] and bool(
                    np.allclose(pred,reference[offset:offset+pred.size],rtol=1e-4,atol=1e-4))
                offset+=pred.size
            reference_errors.append(float(np.max(np.abs(np.concatenate(predictions)-reference))))
        sample=[]
        for n, qn in registry:
            if len(n.outputs) != len(qn.outputs):
                raise ValueError('Output count mismatch: '+n.name)
            for oi,(ft,qt) in enumerate(zip(n.outputs,qn.outputs)):
                if ft.name != qt.name:
                    raise ValueError('Tensor name mismatch: '+n.name)
                f,q=array(ft.betensor),array(qt.betensor)
                m,d=measure(f,q,qt)
                m.update(name=n.name,type=str(n.type),layer_id=int(n.attrs['layer_id']),
                         output_index=oi,tensor=ft.name,sample=i)
                sample.append(m)
                if n.name in args.observe:
                    pooled.setdefault(n.name+f'/o{oi}',[]).append(f.astype(np.float32).ravel())
                # Last-sample full dump plus every-sample suspect context. Compressed
                # bundles contain float values, integer codes and dequantized values.
                if i == count-1 or n.name in args.observe:
                    folder=out/'tensors'/f'{i:02d}'; folder.mkdir(parents=True,exist_ok=True)
                    # Native node names may contain '/' and ':' (MediaPipe).
                    target=folder/f'{m["layer_id"]}-o{oi}.npz'
                    np.savez_compressed(target,float=f.astype(np.float32),
                                        quant=q.astype(np.float32 if is_float(qt.dtype) else np.int64),
                                        dequant=d.astype(np.float32))
        records.extend(sample)
        endpoint.append([array(t.betensor).reshape(-1).tolist() for t in qg.output_tensors])
        float_endpoints.append([array(t.betensor).reshape(-1).tolist() for t in fg.output_tensors])
        print(name,i,'done',flush=True)
    result=dict(source='中期辅导专家建议',name=name,samples=count,
                registration='all existing matched node outputs; PyGraph.forward(keep_tensors=True)',
                folded_float_constants=unmatched,
                input_sha256=sha(data),old_last_dump_input_audit=dump_audit,
                files={str(p):sha(p) for p in [float_txt,float_bin,quant_txt,quant_bin,data,label] if p},
                quant_bin_matches_compiled=sha(quant_bin)==sha(compiled_bin) if compiled_bin and compiled_bin.exists() else None,
                float_reference_max_abs=max(reference_errors) if reference_errors else None,
                float_reference_max_abs_by_output=[max(v) if v else None for v in reference_errors_by_output],
                float_reference_equivalent_by_output=reference_equivalent_by_output if labels is not None else None,
                output_tensor_names=[t.name for t in fg.output_tensors],
                float_endpoint_values=float_endpoints,
                host_vs_optimizer_input_code_mismatches=input_code_mismatches,
                records=records,endpoint_quant_codes=endpoint)
    layers=[]
    for n,qn in registry:
        rows=[r for r in records if r['name']==n.name and r['output_index']==0]
        valid=[r for r in rows if r['cosine'] is not None]
        r=dict(name=n.name,type=str(n.type),layer_id=int(n.attrs['layer_id']),
               mean_cosine=float(np.mean([r['cosine'] for r in valid])) if valid else None,
               mean_relative_l2=float(np.mean([r['relative_l2'] for r in rows if r['relative_l2'] is not None])) if any(r['relative_l2'] is not None for r in rows) else None,
               degenerate_samples=sum(r['degenerate'] for r in rows),
               float_min=min(r['float_min'] for r in rows),float_max=max(r['float_max'] for r in rows),
               per_sample_p999_min=min(r['float_p999'] for r in rows),per_sample_p999_max=max(r['float_p999'] for r in rows))
        if 'outside_count' in rows[0]:
            r.update(representable_min=rows[0]['representable_min'],representable_max=rows[0]['representable_max'],
                     outside_fraction=sum(v['outside_count'] for v in rows)/sum(v['elements'] for v in rows),
                     reference_round_clip_fraction=sum(v['reference_round_clip_count'] for v in rows)/sum(v['elements'] for v in rows))
        layers.append(r)
    result['layers']=layers
    result['pooled_distributions']={}
    for key,chunks in pooled.items():
        values=np.concatenate(chunks)
        result['pooled_distributions'][key]=dict(elements=int(values.size),min=float(values.min()),
            max=float(values.max()),p999=float(np.percentile(values,99.9)),
            abs_p999=float(np.percentile(np.abs(values),99.9)))
    # Explicit diagnostic threshold; zero-norm layers remain separately reported.
    result['first_cosine_below_099']=next((r for r in layers if r['mean_cosine'] is not None and r['mean_cosine']<.99),None)
    (out/'analysis.json').write_text(json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False)+'\n')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--old',type=Path,required=True)
    p.add_argument('--recovery',type=Path)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--samples',type=int,default=20)
    p.add_argument('--runs',nargs='+',default=['L1_v1','L2_v2','L3_v3','L3a_weight_perchannel_only','L3b_act_asym_only'])
    p.add_argument('--observe',nargs='*',default=['Conv_5','Conv_7','Conv_8','Add_9','Conv_11'])
    p.add_argument('--float-txt',type=Path)
    p.add_argument('--float-bin',type=Path)
    p.add_argument('--quant-txt',type=Path)
    p.add_argument('--quant-bin',type=Path)
    p.add_argument('--data',type=Path)
    p.add_argument('--label',type=Path)
    p.add_argument('--name',default='model')
    args=p.parse_args(); torch.set_num_threads(4)
    runs={'L1_v1':('v1_calibration',False),'L2_v2':('v2_training_normalization',True),
          'L3_v3':('v3_w8_channel',True),'L3a_weight_perchannel_only':('v2_training_normalization',True),
          'L3b_act_asym_only':('v2_training_normalization',True)}
    with torch.no_grad():
        if args.float_txt:
            if not all([args.float_bin,args.quant_txt,args.quant_bin,args.data]):
                p.error('Generic mode requires float/quant txt/bin and data')
            analyze(args,args.name)
        else:
            if not args.recovery:
                p.error('Handpose mode requires --recovery')
            for name in args.runs:
                analyze(args,name,*runs[name])


if __name__=='__main__':
    main()
