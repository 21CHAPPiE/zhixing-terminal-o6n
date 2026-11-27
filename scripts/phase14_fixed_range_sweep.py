#!/usr/bin/env python3
"""固定量化范围并逐项验证（S0–S3，白皮书第 6.2 节）。

用途：已安装的 CixBuilder Optimizer 支持按节点指定 in_ir 校准策略。本工具在浮点 IR 的副本中，
按顺序为若干节点（默认输入 input_1、presence 概率 Identity_1、handedness 概率 Identity_2）写入
固定的 layer_top_range=[[0.0,1.0]]，生成逐项累加的 S0（对照）、S1、S2、S3 四组编译任务；每组在
x86 上量化、编译后，在开发板上用同一批输入与 FP32 参考比较，逐组记录关键点偏差、概率输出一致数
和输入截断比例。整个过程不修改 SDK。

子命令：

  prepare    任意机器（纯文本处理）
             输入：浮点 IR（*_s.txt）、以及编译机上浮点权重/校准集/评估集/标签/统计文件的路径
             输出：<out>/ir/S*.txt、<out>/runs/S*/opt.cfg、PLAN.json、MANIFEST.json
  compile    x86_64 + Python 3.10 + CixBuilder（cixopt、cixgb、cixpack 在 PATH 中，纯 CPU）
             输入：prepare 生成的目录和组名
             输出：<package>/runs/<组>/out/、<组>/<模型名>.cix、<组>/logs/、<组>/BUILD.json
  reference  任意装有 onnxruntime 的机器
             输入：FP32 ONNX 模型、输入张量 .npy
             输出：参考输出 .npz（每个输出头一个数组，形状 N×元素数）
  evaluate   开发板（/dev/aipu 与 libnoe 可用）
             输入：某一组的 CIX、输入 .npy、reference 生成的 .npz，可选该组量化 IR 与对照组结果
             输出：<out>.json 与同名 .npz（各输出头的反量化值和原始码值）
  summarize  任意机器
             输入：各组 evaluate 生成的 .json
             输出：标准输出上的对照表（--csv 可另存）

示例：
  python3 scripts/phase14_fixed_range_sweep.py prepare --float-ir <浮点IR.txt> --out <任务包目录> \\
      --bin <编译机上的浮点IR.bin> --calibration-data <编译机上的校准集.npy> \\
      --evaluation-data <编译机上的评估集.npy> --label <编译机上的标签.npy> [--statistic-file <统计.npy>]
  python3 scripts/phase14_fixed_range_sweep.py compile --package <任务包目录> --stage S1_input_fixed
  python3 scripts/phase14_fixed_range_sweep.py reference --onnx <模型.onnx> --inputs <评估输入.npy> --out <fp32参考.npz>
  python3 scripts/phase14_fixed_range_sweep.py evaluate --cix <任务包目录>/runs/S1_input_fixed/hand_landmark_lite.cix \\
      --inputs <评估输入.npy> --reference <fp32参考.npz> --out <结果目录>/S1_input_fixed
  python3 scripts/phase14_fixed_range_sweep.py summarize <结果目录>/S*.json

所有路径都由命令行给出，没有默认值；输出文件或目录已存在时拒绝覆盖。
"""
import argparse
import configparser
import csv
import hashlib
from importlib import metadata
import io
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NODES = ['input_1', 'Identity_1', 'Identity_2']
DEFAULT_LABELS = ['input', 'presence', 'handedness']
DEFAULT_HEADS = ['Identity', 'Identity_1', 'Identity_2', 'Identity_3']
DEFAULT_PROBABILITY_HEADS = ['Identity_1', 'Identity_2']
DEFAULT_TARGET = 'X2_1204MP3'
DEFAULT_BUILDER_VERSION = '6.1.3407.2'


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def require_file(path, what):
    if path is None:
        raise SystemExit(f'缺少参数：{what}')
    path = Path(path)
    if not path.is_file():
        raise SystemExit(f'{what} 不存在：{path}')
    return path


def fresh_dir(path):
    path = Path(path)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise SystemExit(f'输出目录已存在且非空，拒绝覆盖：{path}')
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_inputs(path, shape=None, limit=0):
    """Memory-mapped N×H×W×C inputs; --input-shape reshapes flattened arrays such as (N, H*W*C)."""
    x = np.load(path, mmap_mode='r')
    if shape:
        x = x.reshape(-1, *shape)
    if limit:
        x = x[:limit]
    if len(x) == 0:
        raise SystemExit(f'输入为空：{path}')
    return x


# ------------------------------------------------------------- planning (pure)

def stage_plan(nodes, labels):
    """S0 is the unmodified control; stage k fixes the first k nodes (one new factor per stage)."""
    if len(nodes) != len(labels):
        raise ValueError('--nodes 与 --labels 数量必须一致')
    if len(set(nodes)) != len(nodes):
        raise ValueError('--nodes 不能重复')
    plan = [dict(name='S0_control', fixed_nodes=[], added=None)]
    for k, (node, label) in enumerate(zip(nodes, labels), 1):
        plan.append(dict(name=f'S{k}_{label}_fixed', fixed_nodes=list(nodes[:k]), added=node))
    return plan


def parse_range(text):
    try:
        lo, hi = (float(v) for v in text.split(','))
    except ValueError:
        raise ValueError(f'--range 应为 "下限,上限"，实际为 {text!r}') from None
    if not lo < hi:
        raise ValueError('--range 下限必须小于上限')
    return lo, hi


def fix_ranges(text, nodes, value_range=(0.0, 1.0)):
    """Insert layer_top_range after layer_top_type for every named node; nothing else changes."""
    blocks = text.split('\n\n')
    found = []
    literal = f'layer_top_range=[[{value_range[0]!r},{value_range[1]!r}]]'
    for i, block in enumerate(blocks):
        match = re.search(r'^layer_name=(.*)$', block, re.M)
        if not match or match[1] not in nodes:
            continue
        if re.search(r'^layer_top_range=', block, re.M):
            raise ValueError(f'节点 {match[1]} 已有 layer_top_range，请使用未量化的浮点 IR')
        top_type = re.search(r'^layer_top_type=\[([^\]]*)\]$', block, re.M)
        if top_type is None:
            raise ValueError(f'节点 {match[1]} 缺少 layer_top_type')
        if len(top_type[1].split(',')) != 1:
            raise ValueError(f'节点 {match[1]} 有多个输出，本工具只处理单输出节点')
        blocks[i] = block[:top_type.end()] + '\n' + literal + block[top_type.end():]
        found.append(match[1])
    missing = sorted(set(nodes) - set(found))
    if missing:
        raise ValueError(f'浮点 IR 中找不到节点：{missing}')
    if len(found) != len(set(found)):
        raise ValueError('同名节点出现多次，无法确定要修改哪一个')
    return '\n\n'.join(blocks)


def strategy(nodes):
    return 'mean & ' + ''.join('<{^' + re.escape(n) + '$}:in_ir>' for n in nodes) if nodes else None


def optimizer_config(graph, args):
    """configparser text for one stage; every data path is taken as given (paths on the compile host)."""
    config = configparser.ConfigParser()
    config.optionxform = str
    common = {'graph': graph, 'bin': args.bin, 'model_name': args.model_name, 'output_dir': './out',
              'calibration_data': args.calibration_data, 'dataset': 'numpydataset',
              'save_statistic_info': 'True', 'cast_dtypes_for_lib': 'True', 'metric': 'CosDistanceMetric',
              'data': args.evaluation_data, 'label': args.label,
              'similarity_data_num': str(args.similarity_data_num), 'write_similarity_to_ir': 'True',
              'dump': 'True', 'dump_dir': './opt_dump'}
    if args.statistic_file:
        common['statistic_file'] = args.statistic_file
    if args.strategy:
        common['calibration_strategy_for_activation'] = args.strategy
    config['Common'] = common
    stream = io.StringIO()
    config.write(stream)
    return stream.getvalue()


# ------------------------------------------------------------- metrics (pure)

def range_audit(values, meta, codes=None):
    """Float values outside the representable range vs values clipped after rounding (q = round(r*s - zp))."""
    v = np.asarray(values, dtype=np.float64)
    dt = np.dtype(meta['dtype'])
    if np.issubdtype(dt, np.floating):
        return dict(dtype=str(dt), float_tensor=True, reference_round_clip_fraction=0.0, reference_outside_fraction=0.0)
    limits = np.iinfo(dt)
    scale, zp = float(meta['scale']), float(meta['zero_point'])
    lo, hi = (limits.min + zp) / scale, (limits.max + zp) / scale
    q = np.rint(v * scale - zp)
    result = dict(dtype=str(dt), real_min=float(lo), real_max=float(hi),
                  reference_outside_fraction=float(((v < lo) | (v > hi)).mean()),
                  reference_round_clip_fraction=float(((q < limits.min) | (q > limits.max)).mean()))
    if codes is not None:
        codes = np.asarray(codes)
        result.update(npu_at_min_fraction=float((codes == limits.min).mean()),
                      npu_at_max_fraction=float((codes == limits.max).mean()))
    return result


def head_metrics(reference, values, probability=False, threshold=0.5):
    f = np.asarray(reference, dtype=np.float64).reshape(len(reference), -1)
    v = np.asarray(values, dtype=np.float64).reshape(len(values), -1)
    if f.shape != v.shape:
        raise ValueError(f'参考与 NPU 输出形状不同：{f.shape} 对 {v.shape}')
    entry = dict(mae=float(np.abs(f - v).mean()), max_abs=float(np.abs(f - v).max()),
                 relative_l2=float(np.mean(np.linalg.norm(v - f, axis=1) / (np.linalg.norm(f, axis=1) + 1e-30))))
    if probability:
        agree = (f >= threshold) == (v >= threshold)
        entry.update(agreement_count=int(np.count_nonzero(agree)), agreement_rate=float(agree.mean()),
                     fp32_positive_count=int((f >= threshold).sum()), npu_positive_count=int((v >= threshold).sum()))
    return entry


def mean_keypoint_xy(reference, values, keypoints):
    diff = (np.asarray(values, dtype=np.float64).reshape(-1, keypoints, 3)
            - np.asarray(reference, dtype=np.float64).reshape(-1, keypoints, 3))
    return float(np.linalg.norm(diff[..., :2], axis=-1).mean())


def latency_summary(values):
    v = np.asarray(values, dtype=float)
    return dict(n=len(v), mean=float(v.mean()), median=float(np.median(v)), p95=float(np.percentile(v, 95)),
                min=float(v.min()), max=float(v.max()))


def summary_rows(results):
    rows = []
    for r in results:
        row = dict(stage=r.get('stage'), samples=r.get('samples'),
                   input_round_clip_fraction=r.get('input', {}).get('reference_round_clip_fraction'),
                   mean_xy_crop_px=r.get('mean_xy_crop_px'))
        for name, head in r.get('heads', {}).items():
            if 'agreement_count' in head:
                row[f'{name}_agreement'] = f"{head['agreement_count']}/{r.get('samples')}"
        rows.append(row)
    return rows


def format_table(rows):
    if not rows:
        return ''
    keys = list(dict.fromkeys(k for row in rows for k in row))
    def cell(v):
        return f'{v:.6g}' if isinstance(v, float) else ('' if v is None else str(v))
    lines = ['| ' + ' | '.join(keys) + ' |', '|' + '---|' * len(keys)]
    lines += ['| ' + ' | '.join(cell(row.get(k)) for k in keys) + ' |' for row in rows]
    return '\n'.join(lines)


# --------------------------------------------------------------------- commands

def cmd_prepare(args):
    source = require_file(args.float_ir, '--float-ir')
    for name in ('bin', 'calibration_data', 'evaluation_data', 'label'):
        if not getattr(args, name):
            raise SystemExit(f'缺少参数：--{name.replace("_", "-")}（编译机上的路径）')
    value_range = parse_range(args.range)
    plan = stage_plan(args.nodes, args.labels)
    out = fresh_dir(args.out)
    package_root = (args.package_root or str(out.resolve())).rstrip('/')
    text = source.read_text()
    (out / 'ir').mkdir()
    (out / 'runs').mkdir()
    for stage in plan:
        ir = out / 'ir' / (stage['name'] + '.txt')
        ir.write_text(fix_ranges(text, stage['fixed_nodes'], value_range) if stage['fixed_nodes'] else text)
        run = out / 'runs' / stage['name']
        run.mkdir()
        args.strategy = strategy(stage['fixed_nodes'])
        (run / 'opt.cfg').write_text(optimizer_config(f'{package_root}/ir/{stage["name"]}.txt', args))
        stage['calibration_strategy_for_activation'] = args.strategy
    (out / 'PLAN.json').write_text(json.dumps(dict(
        tool='scripts/phase14_fixed_range_sweep.py prepare', float_ir_sha256=sha256(source),
        model_name=args.model_name, fixed_range=list(value_range), stages=plan,
        compile_host_paths=dict(package_root=package_root, bin=args.bin, calibration_data=args.calibration_data,
                                evaluation_data=args.evaluation_data, label=args.label,
                                statistic_file=args.statistic_file),
        selection_rule='one new fixed-range node per stage; compare every stage on the same inputs and FP32 reference'),
        indent=2, ensure_ascii=False) + '\n')
    files = {str(f.relative_to(out)): sha256(f) for f in sorted(out.rglob('*')) if f.is_file()}
    (out / 'MANIFEST.json').write_text(json.dumps(dict(files=files), indent=2) + '\n')
    print(json.dumps(dict(prepared=str(out), stages=[s['name'] for s in plan]), ensure_ascii=False))


def cmd_compile(args):
    package = Path(args.package)
    plan = json.loads(require_file(package / 'PLAN.json', 'PLAN.json（先运行 prepare）').read_text())
    names = [s['name'] for s in plan['stages']]
    if args.stage not in names:
        raise SystemExit(f'未知的组 {args.stage}；可选：{", ".join(names)}')
    run = package / 'runs' / args.stage
    require_file(run / 'opt.cfg', 'opt.cfg')
    if platform.machine() not in ('x86_64', 'AMD64') and not args.allow_any_arch:
        raise SystemExit('compile 需要在 x86_64 的 CixBuilder 环境中运行（开发板只运行编译好的 CIX）')
    for tool in ('cixopt', 'cixgb', 'cixpack'):
        if shutil.which(tool) is None:
            raise SystemExit(f'PATH 中找不到 {tool}；请先激活 CixBuilder 所在的 Python 3.10 环境')
    try:
        version = metadata.version('CixBuilder')
    except metadata.PackageNotFoundError:
        version = None
    if args.expect_builder_version and version != args.expect_builder_version:
        raise SystemExit(f'CixBuilder 版本为 {version}，期望 {args.expect_builder_version}（可用 --expect-builder-version "" 跳过）')
    if (run / 'out').exists():
        raise SystemExit(f'{run / "out"} 已存在，拒绝覆盖')
    model = plan['model_name']
    logs = run / 'logs'
    logs.mkdir(exist_ok=True)
    steps = [('optimizer', ['cixopt', '-c', 'opt.cfg']),
             ('gbuilder', ['cixgb', f'out/{model}_o.txt', '-w', f'out/{model}_o.bin',
                           '--target', args.target, '-o', 'model.bin']),
             ('pack', ['cixpack', 'model.bin', f'{model}.cix', '0', '1'])]
    result = dict(stage=args.stage, builder_version=version, target=args.target, steps=[])
    for name, command in steps:
        start = time.monotonic()
        with (logs / f'{name}.log').open('w') as log:
            try:
                rc = subprocess.run(command, cwd=run, stdout=log, stderr=subprocess.STDOUT,
                                    timeout=args.timeout).returncode
            except subprocess.TimeoutExpired:
                rc = 124
        result['steps'].append(dict(step=name, command=command, exit_code=rc, seconds=round(time.monotonic() - start, 1)))
        if rc != 0:
            break
    cix = run / f'{model}.cix'
    if cix.is_file() and result['steps'][-1]['exit_code'] == 0:
        result['cix_sha256'] = sha256(cix)
    (run / 'BUILD.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
    if 'cix_sha256' not in result:
        raise SystemExit(1)


def cmd_reference(args):
    onnx_path = require_file(args.onnx, '--onnx')
    data_path = require_file(args.inputs, '--inputs')
    if args.out.exists():
        raise SystemExit(f'{args.out} 已存在，拒绝覆盖')
    try:
        import onnxruntime as ort
    except ImportError:
        raise SystemExit('reference 需要 onnxruntime（pip install onnxruntime）') from None
    options = ort.SessionOptions()
    options.intra_op_num_threads = args.threads
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(onnx_path), sess_options=options, providers=['CPUExecutionProvider'])
    input_name = session.get_inputs()[0].name
    names = [v.name for v in session.get_outputs()]
    x = load_inputs(data_path, args.input_shape)
    rows = [[] for _ in names]
    for value in x:
        for bucket, y in zip(rows, session.run(None, {input_name: np.ascontiguousarray(value[None], dtype=np.float32)})):
            bucket.append(np.asarray(y).reshape(-1))
    arrays = {name: np.stack(bucket) for name, bucket in zip(names, rows)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(args.out, **arrays)
    print(json.dumps(dict(out=str(args.out), samples=len(x), outputs={k: list(v.shape) for k, v in arrays.items()},
                          onnx_sha256=sha256(onnx_path), input_sha256=sha256(data_path))))


def cmd_evaluate(args):
    model = require_file(args.cix, '--cix')
    data_path = require_file(args.inputs, '--inputs')
    reference = np.load(require_file(args.reference, '--reference'))
    out_json, out_npz = args.out.with_suffix('.json'), args.out.with_suffix('.npz')
    for path in (out_json, out_npz):
        if path.exists():
            raise SystemExit(f'{path} 已存在，拒绝覆盖')
    heads = args.heads
    missing = [h for h in heads if h not in reference]
    if missing:
        raise SystemExit(f'参考 .npz 缺少输出：{missing}（现有 {list(reference)}）')
    if args.quant_ir:
        text = require_file(args.quant_ir, '--quant-ir').read_text()
        outputs = re.search(r'^output_tensors=\[(.*)\]', text, re.M)[1].split(',')
        if len(outputs) != len(heads):
            raise SystemExit(f'量化 IR 有 {len(outputs)} 个输出，--heads 给了 {len(heads)} 个')
    x = load_inputs(data_path, args.input_shape, args.limit)
    for name in heads:
        if len(reference[name]) < len(x):
            raise SystemExit(f'参考输出 {name} 只有 {len(reference[name])} 个样本，少于输入的 {len(x)} 个')
    sys.path[:0] = [str(ROOT / 'src')]
    from vision_npu.noe import NoeEngine, process_evidence

    outputs, codes, native_ms, forward_ms = [[] for _ in heads], [[] for _ in heads], [], []
    with NoeEngine(model, capture_raw=True) as engine:
        if len(engine.outputs) != len(heads):
            raise SystemExit(f'CIX 有 {len(engine.outputs)} 个输出，--heads 给了 {len(heads)} 个')
        meta = engine.tensor_metadata
        ret, inter = engine.npu.noe_get_tensor_count(engine.graph_id, engine.api.NOE_TENSOR_TYPE_INTER_DUMP)
        for i in range(args.warmup):
            engine.forward([np.ascontiguousarray(x[i % len(x):i % len(x) + 1])])
        for value in x:
            start = time.perf_counter()
            y = engine.forward([np.ascontiguousarray(value[None])])
            forward_ms.append((time.perf_counter() - start) * 1000)
            native_ms.append(engine.last_native_ms)
            for oi, (_, dtype) in enumerate(engine.outputs):
                outputs[oi].append(np.asarray(y[oi]).reshape(-1).copy())
                codes[oi].append(np.frombuffer(engine.last_raw_outputs[oi], dtype=dtype).copy())
    out = {k: np.stack(v) for k, v in zip(heads, outputs)}
    raw = {k: np.stack(v) for k, v in zip(heads, codes)}
    ref = {k: np.asarray(reference[k])[:len(x)] for k in heads}
    head_results = {}
    for oi, name in enumerate(heads):
        entry = head_metrics(ref[name], out[name], probability=name in args.probability_heads, threshold=args.threshold)
        entry['range'] = range_audit(ref[name], meta['outputs'][oi], raw[name])
        head_results[name] = entry
    result = dict(tool='scripts/phase14_fixed_range_sweep.py evaluate', stage=args.stage or model.parent.name,
                  samples=len(x), input_sha256=sha256(data_path), cix_sha256=sha256(model),
                  reference_sha256=sha256(args.reference), tensors=meta,
                  input=range_audit(x, meta['inputs'][0]), heads=head_results,
                  warmup=args.warmup, latency_native_sync_ms=latency_summary(native_ms),
                  latency_forward_ms=latency_summary(forward_ms),
                  latency_scope='batch1; native=noe_job_infer_sync wall time; forward includes host packing/transfer/output',
                  inter_dump_status=int(ret), inter_dump_count=int(inter), process=process_evidence())
    if args.keypoint_head:
        result['mean_xy_crop_px'] = mean_keypoint_xy(ref[args.keypoint_head], out[args.keypoint_head], args.keypoints)
    if args.baseline:
        baseline = np.load(require_file(args.baseline, '--baseline'))
        result['baseline_code_difference'] = {
            name: dict(different=int(np.count_nonzero(raw[name].astype(np.int64) - baseline[name + '_codes'][:len(x)])),
                       max_abs=int(np.abs(raw[name].astype(np.int64) - baseline[name + '_codes'][:len(x)]).max()))
            for name in heads}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    np.savez_compressed(out_npz, **out, **{k + '_codes': v for k, v in raw.items()})
    print(json.dumps({k: v for k, v in result.items() if k not in ('process', 'tensors')}, ensure_ascii=False))


def cmd_summarize(args):
    results = [json.loads(require_file(p, '结果 JSON').read_text()) for p in args.results]
    rows = summary_rows(results)
    print(format_table(rows))
    if args.csv:
        if args.csv.exists():
            raise SystemExit(f'{args.csv} 已存在，拒绝覆盖')
        keys = list(dict.fromkeys(k for row in rows for k in row))
        with args.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=keys)
            writer.writeheader()
            writer.writerows(rows)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('prepare', help='生成 S0–S3 的浮点 IR 副本与 Optimizer 配置（任意机器）')
    p.add_argument('--float-ir', type=Path, required=True, help='未量化的浮点 IR 文本（如 hand_landmark_lite_s.txt）')
    p.add_argument('--out', type=Path, required=True, help='任务包输出目录（必须不存在或为空）')
    p.add_argument('--package-root', help='任务包在编译机上的绝对路径（默认就是 --out 的绝对路径）')
    p.add_argument('--bin', help='编译机上与浮点 IR 配套的 .bin')
    p.add_argument('--calibration-data', help='编译机上的校准集 .npy')
    p.add_argument('--evaluation-data', help='编译机上 Optimizer 相似度评估用的输入 .npy')
    p.add_argument('--label', help='编译机上与评估输入对应的 FP32 标签 .npy')
    p.add_argument('--statistic-file', help='可选：已有的校准统计 .npy（复用可减少重复统计）')
    p.add_argument('--model-name', default='hand_landmark_lite', help='模型名（决定 out/<名>_o.txt 和 <名>.cix）')
    p.add_argument('--nodes', nargs='+', default=DEFAULT_NODES, help=f'按顺序逐个固定范围的节点（默认 {DEFAULT_NODES}）')
    p.add_argument('--labels', nargs='+', default=DEFAULT_LABELS, help=f'各节点在组名中的简称（默认 {DEFAULT_LABELS}）')
    p.add_argument('--range', default='0.0,1.0', help='固定的范围 "下限,上限"（默认 0.0,1.0）')
    p.add_argument('--similarity-data-num', type=int, default=20, help='Optimizer 相似度评估的样本数（默认 20）')
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser('compile', help='在 x86 上对一组运行 cixopt + cixgb + cixpack')
    p.add_argument('--package', type=Path, required=True, help='prepare 生成的任务包目录（在编译机上）')
    p.add_argument('--stage', required=True, help='组名，如 S0_control、S1_input_fixed')
    p.add_argument('--target', default=DEFAULT_TARGET, help=f'NPU 目标（默认 {DEFAULT_TARGET}）')
    p.add_argument('--expect-builder-version', default=DEFAULT_BUILDER_VERSION,
                   help=f'要求的 CixBuilder 版本（默认 {DEFAULT_BUILDER_VERSION}，传空字符串跳过检查）')
    p.add_argument('--timeout', type=int, default=14400, help='每一步的超时秒数（默认 14400）')
    p.add_argument('--allow-any-arch', action='store_true', help='不检查是否为 x86_64')
    p.set_defaults(func=cmd_compile)

    p = sub.add_parser('reference', help='用 onnxruntime 生成 FP32 参考输出')
    p.add_argument('--onnx', type=Path, required=True, help='FP32 ONNX 模型')
    p.add_argument('--inputs', type=Path, required=True, help='输入张量 .npy（N×H×W×C）')
    p.add_argument('--out', type=Path, required=True, help='输出 .npz（不得已存在）')
    p.add_argument('--input-shape', type=int, nargs='+', help='可选：每个样本的形状（如 224 224 3），用于把展平保存的输入还原')
    p.add_argument('--threads', type=int, default=4, help='onnxruntime 线程数（默认 4）')
    p.set_defaults(func=cmd_reference)

    p = sub.add_parser('evaluate', help='在板端运行一组 CIX 并与 FP32 参考比较（需要 /dev/aipu 与 libnoe）')
    p.add_argument('--cix', type=Path, required=True, help='该组编译出的 .cix')
    p.add_argument('--inputs', type=Path, required=True, help='评估输入 .npy（N×H×W×C）')
    p.add_argument('--reference', type=Path, required=True, help='reference 生成的 FP32 参考 .npz')
    p.add_argument('--out', type=Path, required=True, help='结果路径前缀，写出 <前缀>.json 和 <前缀>.npz')
    p.add_argument('--stage', help='组名（默认取 CIX 所在目录名）')
    p.add_argument('--quant-ir', type=Path, help='可选：该组的量化 IR（out/<模型名>_o.txt），核对输出个数')
    p.add_argument('--baseline', type=Path, help='可选：对照组 evaluate 生成的 .npz，统计原始码值差异')
    p.add_argument('--heads', nargs='+', default=DEFAULT_HEADS, help=f'输出头名称，按 CIX 输出顺序（默认 {DEFAULT_HEADS}）')
    p.add_argument('--probability-heads', nargs='*', default=DEFAULT_PROBABILITY_HEADS,
                   help=f'按阈值统计一致数的概率输出（默认 {DEFAULT_PROBABILITY_HEADS}）')
    p.add_argument('--threshold', type=float, default=0.5, help='概率判定阈值（默认 0.5）')
    p.add_argument('--keypoint-head', default='Identity', help='关键点输出头（传空字符串跳过 XY 偏差）')
    p.add_argument('--keypoints', type=int, default=21, help='关键点个数（默认 21，每点 x,y,z）')
    p.add_argument('--warmup', type=int, default=3, help='预热次数（默认 3，不计入统计）')
    p.add_argument('--input-shape', type=int, nargs='+', help='可选：每个样本的形状（如 224 224 3），用于把展平保存的输入还原')
    p.add_argument('--limit', type=int, default=0, help='只用前 N 个输入（默认全部）')
    p.set_defaults(func=cmd_evaluate)

    p = sub.add_parser('summarize', help='把各组 evaluate 结果汇总成对照表')
    p.add_argument('results', nargs='+', type=Path, help='evaluate 生成的 .json')
    p.add_argument('--csv', type=Path, help='可选：另存为 CSV（不得已存在）')
    p.set_defaults(func=cmd_summarize)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
