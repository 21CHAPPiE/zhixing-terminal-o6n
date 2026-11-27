#!/usr/bin/env python3
"""用调试版 CIX 读取此芯 NPU 板端的中间层输出（白皮书第 6.4 节）。

用途：原 CIX 的 NOE_TENSOR_TYPE_INTER_DUMP 数量为 0，无法直接读取中间层。本工具在冻结的量化 IR
副本中把目标层的输出张量（layer_top）追加到文件头的 output_tensors，层定义和量化权重保持不变，
编译出独立的调试版 CIX；板端把新增的输出当作普通 NOE_TENSOR_TYPE_OUTPUT 读取，并逐样本核对
原有输出是否保持不变。调试版 CIX 是新模型，不能当作原 CIX 的内部 dump。

三个子命令，分别在不同机器上运行：

  prepare  任意机器（纯文本处理）
           输入：量化 IR（*_quant_s.txt 等）、对应的量化权重 .bin、目标层号 --layer-id
           输出：<out>/model/debug_quant.txt、<out>/model/<权重>.bin、PROVENANCE.json、MANIFEST.json
  build    x86_64 + Python 3.10 + CixBuilder（cixgb、cixpack 在 PATH 中，纯 CPU）
           输入：prepare 生成的目录
           输出：<package>/debug.cix、<package>/logs/、<package>/BUILD.json
  read     开发板（/dev/aipu 与 libnoe 可用）
           输入：原 CIX、调试版 CIX、输入张量 .npy（N×H×W×C），可选 PROVENANCE.json 和
                 phase14_midterm_layers.py 导出的 Optimizer 逐层张量目录（tensors/）
           输出：<out>/result.json、<out>/per-sample.csv，可选 <out>/tensors/NN.npz

示例：
  python3 scripts/phase14_debug_cix_probe.py prepare --quant-ir <量化IR.txt> --quant-bin <量化IR.bin> --layer-id 1 --out <调试包目录>
  python3 scripts/phase14_debug_cix_probe.py build --package <调试包目录>
  python3 scripts/phase14_debug_cix_probe.py read --original-cix <原模型.cix> --debug-cix <调试包目录>/debug.cix \\
      --provenance <调试包目录>/PROVENANCE.json --inputs <输入.npy> --reference-dir <Optimizer输出>/tensors --out <结果目录>

所有路径都由命令行给出，没有默认值；输出目录必须不存在或为空，不会覆盖已有结果。
"""
import argparse
import csv
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = 'X2_1204MP3'
DEFAULT_BUILDER_VERSION = '6.1.3407.2'
REFERENCE_PATTERN = '{sample:02d}/{layer_id}-o{output_index}.npz'


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def fresh_dir(path):
    """Create an empty output directory; refuse to mix with earlier results."""
    path = Path(path)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise SystemExit(f'输出目录已存在且非空，拒绝覆盖：{path}')
    path.mkdir(parents=True, exist_ok=True)
    return path


def require_file(path, what):
    if path is None:
        raise SystemExit(f'缺少参数：{what}')
    path = Path(path)
    if not path.is_file():
        raise SystemExit(f'{what} 不存在：{path}')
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


# ---------------------------------------------------------------- IR text (pure)

def _field(block, key):
    match = re.search(rf'^{re.escape(key)}=(.*)$', block, re.M)
    return None if match is None else match[1]


def _bracket_items(value):
    value = value.strip()
    if not (value.startswith('[') and value.endswith(']')):
        raise ValueError(f'不是列表字段：{value[:60]}')
    inner = value[1:-1]
    return [] if not inner else inner.split(',')


def find_layer_block(text, layer_id):
    blocks = text.split('\n\n')
    for index, block in enumerate(blocks[1:], 1):
        if re.search(rf'^layer_id={int(layer_id)}$', block, re.M):
            return index, block
    raise ValueError(f'量化 IR 中没有 layer_id={layer_id}')


def layer_output_info(block, output_index=0):
    """Name, shape, dtype, scale and zero point of one layer_top entry."""
    tops = _bracket_items(_field(block, 'layer_top') or '')
    if not 0 <= output_index < len(tops):
        raise ValueError(f'该层只有 {len(tops)} 个输出，--output-index {output_index} 越界')
    info = dict(tensor=tops[output_index], layer_type=_field(block, 'layer_type'),
                layer_name=_field(block, 'layer_name'))
    shapes = _field(block, 'layer_top_shape')
    if shapes:
        info['shape'] = json.loads(shapes)[output_index]
    types = _field(block, 'layer_top_type')
    if types:
        info['dtype'] = _bracket_items(types)[output_index]
    for key, name in (('layer_top_scale', 'scale'), ('layer_top_zp', 'zero_point')):
        value = _field(block, key)
        if value:
            items = json.loads(value)
            info[name] = items[output_index] if isinstance(items, list) else items
    return info


def add_probe_output(text, layer_id, output_index=0, model_bin=None):
    """Append one layer output to the header's output_tensors; nothing else may change."""
    header, sep, body = text.partition('\n\n')
    if not sep:
        raise ValueError('量化 IR 缺少文件头与层定义之间的空行')
    outputs_field = _field(header, 'output_tensors')
    if outputs_field is None:
        raise ValueError('文件头中没有 output_tensors')
    original = _bracket_items(outputs_field)
    _, block = find_layer_block(text, layer_id)
    info = layer_output_info(block, output_index)
    if info['tensor'] in original:
        raise ValueError(f'目标张量已经是模型输出：{info["tensor"]}')
    new_header = re.sub(r'^output_tensors=\[.*\]$', lambda _: 'output_tensors=[' + ','.join([*original, info['tensor']]) + ']',
                        header, count=1, flags=re.M)
    if model_bin is not None:
        if _field(header, 'model_bin') is None:
            raise ValueError('文件头中没有 model_bin')
        new_header = re.sub(r'^model_bin=.*$', lambda _: 'model_bin=' + model_bin, new_header, count=1, flags=re.M)
    updated = new_header + sep + body
    # Layer blocks (and therefore all frozen quantization parameters) stay byte-identical.
    if updated.partition('\n\n')[2] != body:
        raise AssertionError('层定义被意外修改')
    info.update(layer_id=int(layer_id), output_index=int(output_index), original_outputs=original,
                probe_output_index=len(original))
    return updated, info


# ------------------------------------------------------------ comparison (pure)

def dequantize(codes, scale, zero_point):
    """Same convention as src/vision_npu/noe.py: real = (q + zero_point) / scale."""
    return (np.asarray(codes, dtype=np.float64) + float(zero_point)) / float(scale)


def compare_layer(codes, scale, zero_point, reference_float=None, reference_quant=None):
    """Board codes vs Optimizer float/quant tensors of the same layer and sample."""
    codes = np.asarray(codes)
    row = dict(elements=int(codes.size), code_min=int(codes.min()), code_max=int(codes.max()))
    real = dequantize(codes, scale, zero_point)
    if reference_float is not None:
        f = np.asarray(reference_float, dtype=np.float64).reshape(real.shape)
        fn, dn = np.linalg.norm(f.ravel()), np.linalg.norm(real.ravel())
        row.update(cosine=None if fn == 0 or dn == 0 else float(f.ravel() @ real.ravel() / (fn * dn)),
                   relative_l2=None if fn == 0 else float(np.linalg.norm((real - f).ravel()) / fn))
    if reference_quant is not None:
        q = np.asarray(reference_quant).astype(np.int64).reshape(codes.shape)
        diff = codes.astype(np.int64) - q
        row.update(different_quant_codes=int(np.count_nonzero(diff)),
                   max_quant_code_difference=int(np.abs(diff).max()))
    return row


def summarize(records, head_different, head_max):
    def mean(key):
        values = [r[key] for r in records if r.get(key) is not None]
        return float(np.mean(values)) if values else None
    summary = dict(samples=len(records), original_head_different_codes=head_different,
                   original_head_max_code_difference=head_max,
                   original_heads_unchanged=all(v == 0 for v in head_different),
                   mean_cosine=mean('cosine'), mean_relative_l2=mean('relative_l2'))
    if any('different_quant_codes' in r for r in records):
        summary.update(layer_codes_compared=int(sum(r['elements'] for r in records)),
                       layer_different_codes=int(sum(r['different_quant_codes'] for r in records)),
                       max_quant_code_difference=int(max(r['max_quant_code_difference'] for r in records)))
    return summary


# --------------------------------------------------------------------- commands

def cmd_prepare(args):
    ir = require_file(args.quant_ir, '--quant-ir')
    weights = require_file(args.quant_bin, '--quant-bin')
    out = fresh_dir(args.out)
    text = ir.read_text()
    updated, info = add_probe_output(text, args.layer_id, args.output_index, 'model/' + weights.name)
    (out / 'model').mkdir()
    (out / 'model/debug_quant.txt').write_text(updated)
    shutil.copyfile(weights, out / 'model' / weights.name)
    provenance = dict(tool='scripts/phase14_debug_cix_probe.py prepare', quant_ir_sha256=sha256(ir),
                      quant_bin_sha256=sha256(weights), weights_file='model/' + weights.name,
                      added_tensor=info.pop('tensor'), **info,
                      assertion='all layer blocks and quantized weights unchanged; only output_tensors and model_bin differ')
    (out / 'PROVENANCE.json').write_text(json.dumps(provenance, indent=2, ensure_ascii=False) + '\n')
    files = {str(f.relative_to(out)): sha256(f) for f in sorted(out.rglob('*')) if f.is_file()}
    (out / 'MANIFEST.json').write_text(json.dumps(dict(files=files), indent=2) + '\n')
    print(json.dumps(dict(prepared=str(out), added_tensor=provenance['added_tensor'],
                          probe_output_index=provenance['probe_output_index'],
                          shape=provenance.get('shape'), dtype=provenance.get('dtype')), ensure_ascii=False))


def builder_version():
    try:
        return metadata.version('CixBuilder')
    except metadata.PackageNotFoundError:
        return None


def cmd_build(args):
    package = Path(args.package)
    provenance = json.loads(require_file(package / 'PROVENANCE.json', 'PROVENANCE.json（先运行 prepare）').read_text())
    require_file(package / 'model/debug_quant.txt', 'model/debug_quant.txt')
    require_file(package / provenance['weights_file'], provenance['weights_file'])
    if platform.machine() not in ('x86_64', 'AMD64') and not args.allow_any_arch:
        raise SystemExit('build 需要在 x86_64 的 CixBuilder 环境中运行（开发板只运行编译好的 CIX）')
    for tool in ('cixgb', 'cixpack'):
        if shutil.which(tool) is None:
            raise SystemExit(f'PATH 中找不到 {tool}；请先激活 CixBuilder 所在的 Python 3.10 环境')
    version = builder_version()
    if args.expect_builder_version and version != args.expect_builder_version:
        raise SystemExit(f'CixBuilder 版本为 {version}，期望 {args.expect_builder_version}（可用 --expect-builder-version "" 跳过）')
    for name in ('debug.bin', 'debug.cix'):
        if (package / name).exists():
            raise SystemExit(f'{package / name} 已存在，拒绝覆盖')
    logs = package / 'logs'
    logs.mkdir(exist_ok=True)
    steps = [('gbuilder', ['cixgb', 'model/debug_quant.txt', '-w', provenance['weights_file'],
                           '--target', args.target, '-o', 'debug.bin']),
             ('pack', ['cixpack', 'debug.bin', 'debug.cix', '0', '1'])]
    result = dict(builder_version=version, target=args.target, steps=[])
    for name, command in steps:
        with (logs / f'{name}.log').open('w') as log:
            try:
                rc = subprocess.run(command, cwd=package, stdout=log, stderr=subprocess.STDOUT,
                                    timeout=args.timeout).returncode
            except subprocess.TimeoutExpired:
                rc = 124
        result['steps'].append(dict(step=name, command=command, exit_code=rc))
        if rc != 0:
            break
    if (package / 'debug.cix').is_file() and result['steps'][-1]['exit_code'] == 0:
        result['debug_cix_sha256'] = sha256(package / 'debug.cix')
    (package / 'BUILD.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))
    if 'debug_cix_sha256' not in result:
        raise SystemExit(1)


def load_engine():
    sys.path[:0] = [str(ROOT / 'src')]
    from vision_npu.noe import NoeEngine
    return NoeEngine


def cmd_read(args):
    original = require_file(args.original_cix, '--original-cix')
    debug = require_file(args.debug_cix, '--debug-cix')
    data_path = require_file(args.inputs, '--inputs')
    provenance = json.loads(require_file(args.provenance, '--provenance').read_text()) if args.provenance else {}
    reference_dir = Path(args.reference_dir) if args.reference_dir else None
    if reference_dir is not None and not reference_dir.is_dir():
        raise SystemExit(f'--reference-dir 不存在：{reference_dir}')
    out = fresh_dir(args.out)
    data = load_inputs(data_path, args.input_shape, args.limit)
    NoeEngine = load_engine()

    with NoeEngine(original, capture_raw=True) as engine:
        original_meta = engine.tensor_metadata
        original_dtypes = [dtype for _, dtype in engine.outputs]
        old_codes = []
        for x in data:
            engine.forward([np.ascontiguousarray(x[None])])
            old_codes.append(list(engine.last_raw_outputs))

    heads = len(original_dtypes)
    head_different, head_max, records = [0] * heads, [0] * heads, []
    with NoeEngine(debug, capture_raw=True) as engine:
        meta = engine.tensor_metadata
        if len(meta['outputs']) != heads + 1:
            raise SystemExit(f'调试版 CIX 应比原 CIX 多 1 个输出，实际为 {len(meta["outputs"])} 对 {heads}')
        if meta['inputs'] != original_meta['inputs'] or meta['outputs'][:heads] != original_meta['outputs']:
            raise SystemExit('调试版 CIX 的输入或原有输出描述与原 CIX 不一致')
        probe = meta['outputs'][heads]
        probe_dtype = np.dtype(probe['dtype'])
        shape = provenance.get('shape')
        if shape is not None and int(np.prod(shape)) * probe_dtype.itemsize != probe['bytes']:
            raise SystemExit(f'新增输出 {probe["bytes"]} 字节，与 PROVENANCE 中的形状 {shape} 不符')
        ret, inter_count = engine.npu.noe_get_tensor_count(engine.graph_id, engine.api.NOE_TENSOR_TYPE_INTER_DUMP)
        layer_id = provenance.get('layer_id')
        output_index = provenance.get('output_index', 0)
        for i, x in enumerate(data):
            engine.forward([np.ascontiguousarray(x[None])])
            for oi, dtype in enumerate(original_dtypes):
                a = np.frombuffer(old_codes[i][oi], dtype=dtype).astype(np.int64)
                b = np.frombuffer(engine.last_raw_outputs[oi], dtype=dtype).astype(np.int64)
                head_different[oi] += int(np.count_nonzero(a - b))
                head_max[oi] = max(head_max[oi], int(np.abs(a - b).max()))
            codes = np.frombuffer(engine.last_raw_outputs[heads], dtype=probe_dtype).copy()
            if shape is not None:
                codes = codes.reshape(shape)
            ref_float = ref_quant = None
            if reference_dir is not None:
                if layer_id is None:
                    raise SystemExit('使用 --reference-dir 时需要 --provenance 提供 layer_id')
                ref_path = reference_dir / args.reference_pattern.format(sample=i, layer_id=layer_id,
                                                                         output_index=output_index)
                ref = np.load(require_file(ref_path, '参考张量'))
                ref_float, ref_quant = ref['float'], ref['quant']
            row = dict(sample=i, **compare_layer(codes, probe['scale'], probe['zero_point'], ref_float, ref_quant))
            records.append(row)
            if args.save_tensors:
                folder = out / 'tensors'
                folder.mkdir(exist_ok=True)
                np.savez_compressed(folder / f'{i:02d}.npz', npu_quant=codes,
                                    npu_dequant=dequantize(codes, probe['scale'], probe['zero_point']).astype(np.float32))

    result = dict(tool='scripts/phase14_debug_cix_probe.py read',
                  original_cix_sha256=sha256(original), debug_cix_sha256=sha256(debug), input_sha256=sha256(data_path),
                  added_tensor=provenance.get('added_tensor'), layer_id=layer_id, shape=provenance.get('shape'),
                  probe_output_index=heads, probe_descriptor=probe,
                  inter_dump_status=int(ret), inter_dump_count=int(inter_count),
                  **summarize(records, head_different, head_max),
                  original_descriptors=original_meta, debug_descriptors=meta, records=records,
                  caveat='Debug CIX is a separate model, not an internal dump of the original CIX; '
                         'adding an output may change fusion/tiling, so original heads are re-checked every sample.')
    (out / 'result.json').write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    with (out / 'per-sample.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    print(json.dumps({k: v for k, v in result.items()
                      if k not in ('records', 'original_descriptors', 'debug_descriptors', 'probe_descriptor')},
                     ensure_ascii=False))
    if not result['original_heads_unchanged']:
        print('警告：调试版 CIX 的原有输出与原 CIX 不一致，新增输出改变了编译结果，读到的中间层不可直接采信', file=sys.stderr)
        raise SystemExit(2)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)

    p = sub.add_parser('prepare', help='在量化 IR 副本中追加目标层输出（任意机器）')
    p.add_argument('--quant-ir', type=Path, required=True, help='冻结的量化 IR 文本（如 hand_landmark_lite_quant_s.txt）')
    p.add_argument('--quant-bin', type=Path, required=True, help='与量化 IR 配套的量化权重 .bin')
    p.add_argument('--layer-id', type=int, required=True, help='要读取的层号（IR 中的 layer_id）')
    p.add_argument('--output-index', type=int, default=0, help='该层第几个输出（默认 0）')
    p.add_argument('--out', type=Path, required=True, help='调试包输出目录（必须不存在或为空）')
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser('build', help='在 x86 上用 cixgb + cixpack 编译调试版 CIX，不重新校准')
    p.add_argument('--package', type=Path, required=True, help='prepare 生成的调试包目录')
    p.add_argument('--target', default=DEFAULT_TARGET, help=f'NPU 目标（默认 {DEFAULT_TARGET}）')
    p.add_argument('--expect-builder-version', default=DEFAULT_BUILDER_VERSION,
                   help=f'要求的 CixBuilder 版本（默认 {DEFAULT_BUILDER_VERSION}，传空字符串跳过检查）')
    p.add_argument('--timeout', type=int, default=300, help='每一步的超时秒数（默认 300）')
    p.add_argument('--allow-any-arch', action='store_true', help='不检查是否为 x86_64')
    p.set_defaults(func=cmd_build)

    p = sub.add_parser('read', help='在板端读取新增输出并核对原有输出（需要 /dev/aipu 与 libnoe）')
    p.add_argument('--original-cix', type=Path, required=True, help='原 CIX（用来核对原有输出不变）')
    p.add_argument('--debug-cix', type=Path, required=True, help='build 生成的 debug.cix')
    p.add_argument('--inputs', type=Path, required=True, help='输入张量 .npy，形状 N×H×W×C，与模型浮点输入一致')
    p.add_argument('--provenance', type=Path, help='prepare 生成的 PROVENANCE.json（提供层号、形状和张量名）')
    p.add_argument('--reference-dir', type=Path,
                   help='可选：phase14_midterm_layers.py 导出的 tensors/ 目录，用于和 Optimizer 浮点/量化结果比较')
    p.add_argument('--reference-pattern', default=REFERENCE_PATTERN,
                   help=f'参考张量的相对路径模板（默认 {REFERENCE_PATTERN}）')
    p.add_argument('--input-shape', type=int, nargs='+', help='可选：每个样本的形状（如 224 224 3），用于把展平保存的输入还原')
    p.add_argument('--limit', type=int, default=0, help='只用前 N 个输入（默认全部）')
    p.add_argument('--save-tensors', action='store_true', help='逐样本保存读取到的中间层张量')
    p.add_argument('--out', type=Path, required=True, help='结果目录（必须不存在或为空）')
    p.set_defaults(func=cmd_read)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    main()
