#!/usr/bin/env python3
"""x86 conversion gate: compare every TFLite/ONNX output by explicit names.

Network equivalence alone does not validate the MediaPipe ROI/projection graph.
Inputs must be captured native production ROI tensors, not full-frame resizes.
"""
import argparse
import json
from pathlib import Path


def main():
    import numpy as np
    import onnxruntime as ort
    import tensorflow as tf
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tflite', required=True)
    ap.add_argument('--onnx', required=True)
    ap.add_argument('--inputs', required=True, help='Captured production ROI NHWC float tensors .npy')
    ap.add_argument('--mapping', required=True, help='JSON TFLite output name -> ONNX output name')
    ap.add_argument('--out', required=True)
    args = ap.parse_args()
    out = Path(args.out)
    if out.exists():
        raise FileExistsError(out)
    lite = tf.lite.Interpreter(model_path=args.tflite, num_threads=1); lite.allocate_tensors()
    inp = lite.get_input_details()
    if len(inp) != 1:
        raise ValueError('Expected one input; inspect actual model signature')
    outputs = lite.get_output_details(); mapping = json.loads(Path(args.mapping).read_text())
    session = ort.InferenceSession(args.onnx, providers=['CPUExecutionProvider'])
    if set(mapping) != {v['name'] for v in outputs} or set(mapping.values()) != {v.name for v in session.get_outputs()}:
        raise ValueError('All outputs require a one-to-one name mapping, never match by shape alone')
    names = [v.name for v in session.get_outputs()]
    rows = []
    for tensor in np.load(args.inputs, mmap_mode='r', allow_pickle=False):
        x = tensor[None].astype(inp[0]['dtype'])
        if list(x.shape) != list(inp[0]['shape']):
            raise ValueError('Production input shape mismatch; preserve NHWC')
        lite.set_tensor(inp[0]['index'], x); lite.invoke()
        values = session.run(None, {session.get_inputs()[0].name: x})
        row = {}
        for v in outputs:
            a = lite.get_tensor(v['index']); b = values[names.index(mapping[v['name']])]
            if a.shape != b.shape or not np.isfinite(b).all():
                raise ValueError('Output shape/nonfinite mismatch')
            row[v['name']] = dict(max_abs=float(np.max(np.abs(a-b))),
                                  equivalent=bool(np.allclose(a, b, rtol=1e-4, atol=1e-4)))
        rows.append(row)
    if not rows:
        raise ValueError('No production ROI samples')
    out.write_text(json.dumps(dict(samples=len(rows), rows=rows,
                                   network_equivalent=all(v['equivalent'] for r in rows for v in r.values()),
                                   graph_projection_validated=False, production_switch_allowed=False), indent=2)+'\n')
    return 0 if all(v['equivalent'] for r in rows for v in r.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
