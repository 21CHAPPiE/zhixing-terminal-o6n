"""scripts/phase14_fixed_range_sweep.py：分组计划、IR 改写、配置生成与统计（不需要 NPU）；板端评估需要硬件，自动跳过。"""
import configparser
import importlib.util
import json
import os
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('phase14_fixed_range_sweep', ROOT / 'scripts/phase14_fixed_range_sweep.py')
sweep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sweep)

FLOAT_IR = '\n\n'.join([
    'model_name=toy\nlayer_number=3\ninput_tensors=[input_1_0]\noutput_tensors=[Identity_1_0,Identity_2_0]\nmodel_bin=toy_s.bin',
    'layer_id=0\nlayer_name=input_1\nlayer_type=Input\nlayer_top=[input_1_0]\nlayer_top_shape=[[1,4,4,3]]\nlayer_top_type=[float32]',
    'layer_id=1\nlayer_name=Identity_1\nlayer_type=Sigmoid\nlayer_top=[Identity_1_0]\nlayer_top_shape=[[1,1]]\nlayer_top_type=[float32]',
    'layer_id=2\nlayer_name=Identity_2\nlayer_type=Sigmoid\nlayer_top=[Identity_2_0]\nlayer_top_shape=[[1,1]]\nlayer_top_type=[float32]',
]) + '\n'
PATHS = ['--bin', '/host/toy_s.bin', '--calibration-data', '/host/cal.npy', '--evaluation-data', '/host/eval.npy',
         '--label', '/host/label.npy']


def test_stage_plan_adds_one_factor_per_stage():
    plan = sweep.stage_plan(sweep.DEFAULT_NODES, sweep.DEFAULT_LABELS)
    assert [s['name'] for s in plan] == ['S0_control', 'S1_input_fixed', 'S2_presence_fixed', 'S3_handedness_fixed']
    assert [s['fixed_nodes'] for s in plan] == [[], ['input_1'], ['input_1', 'Identity_1'],
                                                ['input_1', 'Identity_1', 'Identity_2']]
    with pytest.raises(ValueError):
        sweep.stage_plan(['a', 'b'], ['a'])


def test_fix_ranges_inserts_after_top_type_only_for_named_nodes():
    text = sweep.fix_ranges(FLOAT_IR, ['input_1', 'Identity_2'])
    blocks = text.split('\n\n')
    assert 'layer_top_type=[float32]\nlayer_top_range=[[0.0,1.0]]' in blocks[1]
    assert 'layer_top_range' not in blocks[2]
    assert blocks[3].endswith('layer_top_type=[float32]\nlayer_top_range=[[0.0,1.0]]\n')
    assert text.replace('\nlayer_top_range=[[0.0,1.0]]', '') == FLOAT_IR
    with pytest.raises(ValueError, match='找不到节点'):
        sweep.fix_ranges(FLOAT_IR, ['missing'])
    with pytest.raises(ValueError, match='已有 layer_top_range'):
        sweep.fix_ranges(text, ['input_1'])
    assert sweep.parse_range('-1,1') == (-1.0, 1.0)
    with pytest.raises(ValueError):
        sweep.parse_range('1,0')


def test_strategy_string_matches_installed_optimizer_syntax():
    assert sweep.strategy([]) is None
    assert sweep.strategy(['input_1', 'Identity_1', 'Identity_2']) == \
        'mean & <{^input_1$}:in_ir><{^Identity_1$}:in_ir><{^Identity_2$}:in_ir>'


def test_prepare_writes_stage_ir_and_configs(tmp_path):
    ir = tmp_path / 'toy_s.txt'
    ir.write_text(FLOAT_IR)
    out = tmp_path / 'pkg'
    sweep.main(['prepare', '--float-ir', str(ir), '--out', str(out), '--package-root', '/host/pkg', *PATHS])
    assert (out / 'ir/S0_control.txt').read_text() == FLOAT_IR
    assert (out / 'ir/S3_handedness_fixed.txt').read_text().count('layer_top_range=[[0.0,1.0]]') == 3
    config = configparser.ConfigParser()
    config.read(out / 'runs/S2_presence_fixed/opt.cfg')
    common = config['Common']
    assert common['graph'] == '/host/pkg/ir/S2_presence_fixed.txt'
    assert common['calibration_data'] == '/host/cal.npy' and 'statistic_file' not in common
    assert common['calibration_strategy_for_activation'] == 'mean & <{^input_1$}:in_ir><{^Identity_1$}:in_ir>'
    control = configparser.ConfigParser()
    control.read(out / 'runs/S0_control/opt.cfg')
    assert 'calibration_strategy_for_activation' not in control['Common']
    plan = json.loads((out / 'PLAN.json').read_text())
    assert plan['compile_host_paths']['package_root'] == '/host/pkg'
    with pytest.raises(SystemExit, match='拒绝覆盖'):
        sweep.main(['prepare', '--float-ir', str(ir), '--out', str(out), *PATHS])


def test_prepare_reports_missing_compile_host_paths(tmp_path):
    ir = tmp_path / 'toy_s.txt'
    ir.write_text(FLOAT_IR)
    with pytest.raises(SystemExit, match='--bin'):
        sweep.main(['prepare', '--float-ir', str(ir), '--out', str(tmp_path / 'pkg')])
    with pytest.raises(SystemExit, match='PLAN.json'):
        sweep.main(['compile', '--package', str(tmp_path), '--stage', 'S0_control'])


def test_range_audit_separates_outside_and_round_clip():
    meta = dict(dtype='uint8', scale=255 / 0.8, zero_point=0.0)
    values = np.array([0.0, 0.5, 0.8, 0.8015, 1.0])
    audit = sweep.range_audit(values, meta, codes=np.array([0, 128, 255, 255, 255], dtype=np.uint8))
    assert audit['real_max'] == pytest.approx(0.8)
    assert audit['reference_outside_fraction'] == pytest.approx(2 / 5)
    assert audit['reference_round_clip_fraction'] == pytest.approx(1 / 5)
    assert audit['npu_at_max_fraction'] == pytest.approx(3 / 5)
    assert sweep.range_audit(values, dict(dtype='float32', scale=1, zero_point=0))['float_tensor']


def test_head_metrics_and_keypoint_error():
    ref = np.array([[0.9], [0.2], [0.6]])
    npu = np.array([[0.8], [0.7], [0.4]])
    entry = sweep.head_metrics(ref, npu, probability=True)
    assert entry['agreement_count'] == 1 and entry['fp32_positive_count'] == 2 and entry['npu_positive_count'] == 2
    assert entry['max_abs'] == pytest.approx(0.5)
    points = np.zeros((2, 2 * 3))
    moved = points.copy()
    moved[:, 0] = 3.0
    moved[:, 1] = 4.0
    moved[:, 2] = 100.0  # z is excluded from the XY error
    assert sweep.mean_keypoint_xy(points, moved, 2) == pytest.approx(2.5)


def test_summarize_table(tmp_path, capsys):
    results = []
    for stage, xy, agree in (('S0_control', 29.25, 1), ('S3_handedness_fixed', 21.70, 14)):
        path = tmp_path / f'{stage}.json'
        path.write_text(json.dumps(dict(stage=stage, samples=20, mean_xy_crop_px=xy,
                                        input=dict(reference_round_clip_fraction=0.0),
                                        heads=dict(Identity=dict(mae=1.0), Identity_2=dict(agreement_count=agree)))))
        results.append(str(path))
    sweep.main(['summarize', *results, '--csv', str(tmp_path / 'summary.csv')])
    table = capsys.readouterr().out
    assert '| S3_handedness_fixed | 20 | 0 | 21.7 | 14/20 |' in table
    assert (tmp_path / 'summary.csv').read_text().splitlines()[0] == \
        'stage,samples,input_round_clip_fraction,mean_xy_crop_px,Identity_2_agreement'


@pytest.mark.skipif(importlib.util.find_spec('onnxruntime') is None or not os.environ.get('PHASE14_SWEEP_ONNX'),
                    reason='需要 onnxruntime，并用环境变量 PHASE14_SWEEP_ONNX / PHASE14_SWEEP_INPUTS 指定 FP32 模型与输入')
def test_reference_with_onnxruntime(tmp_path):
    sweep.main(['reference', '--onnx', os.environ['PHASE14_SWEEP_ONNX'], '--inputs', os.environ['PHASE14_SWEEP_INPUTS'],
                '--out', str(tmp_path / 'ref.npz')])
    assert len(np.load(tmp_path / 'ref.npz').files) > 0


def _has_npu():
    return Path('/dev/aipu').exists() and importlib.util.find_spec('libnoe') is not None


@pytest.mark.skipif(not _has_npu() or not all(os.environ.get(n) for n in
                    ('PHASE14_SWEEP_CIX', 'PHASE14_SWEEP_INPUTS', 'PHASE14_SWEEP_REFERENCE')),
                    reason='需要此芯 NPU（/dev/aipu 与 libnoe），并用环境变量 PHASE14_SWEEP_CIX / PHASE14_SWEEP_INPUTS / '
                           'PHASE14_SWEEP_REFERENCE 指定模型、输入和 FP32 参考')
def test_evaluate_on_board(tmp_path):
    sweep.main(['evaluate', '--cix', os.environ['PHASE14_SWEEP_CIX'], '--inputs', os.environ['PHASE14_SWEEP_INPUTS'],
                '--reference', os.environ['PHASE14_SWEEP_REFERENCE'], '--limit', '2', '--warmup', '1',
                '--out', str(tmp_path / 'stage')])
    result = json.loads((tmp_path / 'stage.json').read_text())
    assert result['samples'] == 2 and 'mean_xy_crop_px' in result
