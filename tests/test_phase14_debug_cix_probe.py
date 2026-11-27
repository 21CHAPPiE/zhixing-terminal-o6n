"""scripts/phase14_debug_cix_probe.py：IR 改写、比较统计与参数解析（不需要 NPU）；板端读取需要硬件，自动跳过。"""
import importlib.util
import json
import os
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('phase14_debug_cix_probe', ROOT / 'scripts/phase14_debug_cix_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

IR = '\n\n'.join([
    'model_name=toy\nlayer_number=3\ninput_tensors=[in_0]\noutput_tensors=[head_0,head_1]\nmodel_bin=/somewhere/toy_quant.bin',
    'layer_id=0\nlayer_name=in\nlayer_type=Input\nlayer_top=[in_0]\nlayer_top_shape=[[1,4,4,3]]\nlayer_top_type=[uint8]\n'
    'layer_top_scale=[255.0]\nlayer_top_zp=[0]',
    'layer_id=1\nlayer_name=conv;relu\nlayer_type=Convolution\nlayer_bottom=[in_0]\nlayer_top=[conv;relu_0]\n'
    'layer_top_shape=[[1,2,2,8]]\nlayer_top_type=[uint8]\nlayer_top_scale=[42.5]\nlayer_top_zp=[0]',
    'layer_id=2\nlayer_name=head\nlayer_type=FullyConnected\nlayer_top=[head_0,head_1]\n'
    'layer_top_shape=[[1,4],[1,1]]\nlayer_top_type=[int8,uint8]\nlayer_top_scale=[0.7,283.2]\nlayer_top_zp=[0,0]',
]) + '\n'


def test_add_probe_output_appends_only_to_header():
    updated, info = probe.add_probe_output(IR, 1, model_bin='model/toy_quant.bin')
    header, _, body = updated.partition('\n\n')
    assert 'output_tensors=[head_0,head_1,conv;relu_0]' in header
    assert 'model_bin=model/toy_quant.bin' in header
    assert body == IR.partition('\n\n')[2]
    assert info['tensor'] == 'conv;relu_0' and info['probe_output_index'] == 2
    assert info['shape'] == [1, 2, 2, 8] and info['dtype'] == 'uint8'
    assert info['scale'] == 42.5 and info['zero_point'] == 0
    assert info['original_outputs'] == ['head_0', 'head_1']


def test_add_probe_output_selects_second_top_and_rejects_bad_requests():
    with pytest.raises(ValueError, match='已经是模型输出'):
        probe.add_probe_output(IR, 2, output_index=1)
    with pytest.raises(ValueError, match='越界'):
        probe.add_probe_output(IR, 1, output_index=3)
    with pytest.raises(ValueError, match='layer_id=9'):
        probe.add_probe_output(IR, 9)


def test_compare_layer_uses_noe_dequantization_convention():
    codes = np.array([[0, 10], [20, 255]], dtype=np.uint8)
    real = probe.dequantize(codes, 10.0, 5)
    assert np.allclose(real, (codes.astype(float) + 5) / 10)
    row = probe.compare_layer(codes, 10.0, 5, reference_float=real, reference_quant=codes)
    assert row['cosine'] == pytest.approx(1.0)
    assert row['relative_l2'] == pytest.approx(0.0)
    assert row['different_quant_codes'] == 0 and row['max_quant_code_difference'] == 0
    shifted = codes.astype(np.int64).copy()
    shifted[0, 0] = 3
    row = probe.compare_layer(codes, 10.0, 5, reference_quant=shifted)
    assert row['different_quant_codes'] == 1 and row['max_quant_code_difference'] == 3


def test_summarize_flags_changed_original_heads():
    records = [dict(elements=8, cosine=0.9, relative_l2=0.2, different_quant_codes=0, max_quant_code_difference=0),
               dict(elements=8, cosine=0.7, relative_l2=0.4, different_quant_codes=2, max_quant_code_difference=1)]
    s = probe.summarize(records, [0, 0], [0, 0])
    assert s['original_heads_unchanged'] and s['layer_codes_compared'] == 16 and s['layer_different_codes'] == 2
    assert s['mean_cosine'] == pytest.approx(0.8) and s['max_quant_code_difference'] == 1
    assert not probe.summarize(records, [0, 3], [0, 1])['original_heads_unchanged']


def test_prepare_writes_package_and_refuses_to_overwrite(tmp_path):
    ir, weights, out = tmp_path / 'toy_quant.txt', tmp_path / 'toy_quant.bin', tmp_path / 'pkg'
    ir.write_text(IR)
    weights.write_bytes(b'\x01\x02\x03')
    probe.main(['prepare', '--quant-ir', str(ir), '--quant-bin', str(weights), '--layer-id', '1', '--out', str(out)])
    provenance = json.loads((out / 'PROVENANCE.json').read_text())
    assert provenance['added_tensor'] == 'conv;relu_0' and provenance['weights_file'] == 'model/toy_quant.bin'
    assert (out / 'model/toy_quant.bin').read_bytes() == b'\x01\x02\x03'
    assert set(json.loads((out / 'MANIFEST.json').read_text())['files']) == {
        'PROVENANCE.json', 'model/debug_quant.txt', 'model/toy_quant.bin'}
    with pytest.raises(SystemExit, match='拒绝覆盖'):
        probe.main(['prepare', '--quant-ir', str(ir), '--quant-bin', str(weights), '--layer-id', '1', '--out', str(out)])


def test_cli_requires_explicit_paths_and_build_refuses_missing_package(tmp_path):
    with pytest.raises(SystemExit):
        probe.build_parser().parse_args(['read', '--debug-cix', 'x.cix'])
    with pytest.raises(SystemExit, match='PROVENANCE.json'):
        probe.main(['build', '--package', str(tmp_path)])


def test_load_inputs_restores_flattened_shape(tmp_path):
    path = tmp_path / 'x.npy'
    np.save(path, np.zeros((3, 4 * 4 * 3), dtype=np.float32))
    assert probe.load_inputs(path, [4, 4, 3], limit=2).shape == (2, 4, 4, 3)
    np.save(path, np.zeros((0, 4), dtype=np.float32))
    with pytest.raises(SystemExit, match='输入为空'):
        probe.load_inputs(path)


def _hardware_inputs():
    names = ('PHASE14_PROBE_ORIGINAL_CIX', 'PHASE14_PROBE_DEBUG_CIX', 'PHASE14_PROBE_PROVENANCE', 'PHASE14_PROBE_INPUTS')
    values = [os.environ.get(n, '') for n in names]
    return values if all(values) and all(Path(v).is_file() for v in values) else None


def _has_npu():
    return Path('/dev/aipu').exists() and importlib.util.find_spec('libnoe') is not None


@pytest.mark.skipif(not _has_npu() or _hardware_inputs() is None,
                    reason='需要此芯 NPU（/dev/aipu 与 libnoe），并用环境变量 PHASE14_PROBE_ORIGINAL_CIX / '
                           'PHASE14_PROBE_DEBUG_CIX / PHASE14_PROBE_PROVENANCE / PHASE14_PROBE_INPUTS 指定模型与输入')
def test_read_on_board_keeps_original_heads(tmp_path):
    original, debug, provenance, inputs = _hardware_inputs()
    probe.main(['read', '--original-cix', original, '--debug-cix', debug, '--provenance', provenance,
                '--inputs', inputs, '--limit', '2', '--out', str(tmp_path / 'read')])
    result = json.loads((tmp_path / 'read/result.json').read_text())
    assert result['samples'] == 2 and result['original_heads_unchanged']
