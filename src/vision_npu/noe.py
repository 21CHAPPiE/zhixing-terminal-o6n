"""Checked libnoe inference for CIX .cix files, with no silent CPU fallback.

Quantization follows the CIX Model Hub 25 Q3 NOE_Engine convention:
q = round(real * scale - zero_point), real = (q + zero_point) / scale.
"""
from pathlib import Path
import os
import threading
import time

import numpy as np


class NoeEngine:
    backend = 'libnoe:/dev/aipu'

    def __init__(self, model, timeout_ms=5000, *, api=None, capture_raw=False):
        self.model = Path(model).resolve()
        self.timeout_ms = int(timeout_ms)
        if self.timeout_ms <= 0:
            raise ValueError('timeout_ms must be positive')
        if not self.model.is_file():
            raise FileNotFoundError(self.model)
        with self.model.open('rb') as stream:
            if stream.read(80).startswith(b'version https://git-lfs'):
                raise ValueError('Model is a Git LFS pointer, not a compiled .cix model')
        self.mock = api is not None
        self.capture_raw = bool(capture_raw)
        self.last_raw_outputs = []
        self.last_timings_ms = {}
        if api is None:
            if not Path('/dev/aipu').exists():
                raise RuntimeError('/dev/aipu unavailable; check hardware access/sandbox before the driver')
            import libnoe as api
        self.api = api
        self.npu = api.NPU()
        self.graph_id = self.job_id = None
        self.context = False
        self.closed = False
        self.lock = threading.Lock()
        self.last_native_ms = None
        start = time.perf_counter()
        try:
            self._check(self.npu.noe_init_context(), 'init_context')
            self.context = True
            ret, graph_id = self.npu.noe_load_graph(str(self.model))
            self._check(ret, 'load_graph')
            self.graph_id = graph_id
            self.inputs = self._descriptors(api.NOE_TENSOR_TYPE_INPUT)
            self.outputs = self._descriptors(api.NOE_TENSOR_TYPE_OUTPUT)
            ret, job_id = self.npu.noe_create_job(self.graph_id, api.noe_create_job_cfg_t())
            self._check(ret, 'create_job')
            self.job_id = job_id
        except BaseException as error:
            try:
                self.close()
            except Exception as cleanup:
                error.add_note(f'Additional cleanup error: {cleanup}')
            raise
        self.load_ms = (time.perf_counter() - start) * 1000

    @staticmethod
    def _check(ret, operation):
        if ret != 0:
            raise RuntimeError(f'libnoe {operation} failed: status={ret}')

    def _descriptors(self, kind):
        ret, count = self.npu.noe_get_tensor_count(self.graph_id, kind)
        self._check(ret, 'get_tensor_count')
        result = []
        for i in range(count):
            desc = self.npu.noe_get_tensor_descriptor(self.graph_id, kind, i)
            types = self.api.noe_data_type_t
            dtype = next((np.dtype(t) for name, t in (
                ('S8', np.int8), ('U8', np.uint8), ('S16', np.int16),
                ('U16', np.uint16), ('S32', np.int32), ('U32', np.uint32),
                ('F16', np.float16), ('F32', np.float32))
                if getattr(types, 'NOE_DATA_TYPE_' + name, None) == desc.data_type), None)
            if dtype is None:
                raise ValueError(f'Unsupported libnoe tensor dtype {desc.data_type}')
            if desc.size <= 0 or not np.isfinite(desc.scale) or desc.scale <= 0:
                raise ValueError('Invalid libnoe tensor descriptor')
            result.append((desc, dtype))
        if not result:
            raise ValueError('Model has no input/output tensors')
        return result

    @property
    def tensor_metadata(self):
        return {kind: [dict(bytes=int(d.size), dtype=str(t), scale=float(d.scale),
                            zero_point=float(d.zero_point)) for d, t in values]
                for kind, values in [('inputs', self.inputs), ('outputs', self.outputs)]}

    def forward(self, values):
        with self.lock:
            total_start = time.perf_counter()
            timings = dict(input_quantize=0., input_transfer=0., npu_sync=0.,
                           output_transfer=0., output_dequantize=0.)
            self.last_timings_ms = {}
            self.last_raw_outputs = []
            if self.closed:
                raise RuntimeError('libnoe engine is closed')
            if len(values) != len(self.inputs):
                raise ValueError('Input tensor count mismatch')
            for i, (value, (desc, dtype)) in enumerate(zip(values, self.inputs)):
                start = time.perf_counter()
                value = np.asarray(value)
                if not np.isfinite(value).all():
                    raise ValueError('Non-finite input tensor')
                if np.issubdtype(dtype, np.integer):
                    lim = np.iinfo(dtype)
                    packed = np.clip(np.round(value.astype(np.float64) * desc.scale - desc.zero_point),
                                     lim.min, lim.max).astype(dtype)
                else:
                    packed = value.astype(dtype)
                if packed.nbytes != desc.size:
                    raise ValueError(f'Input byte size {packed.nbytes} != {desc.size}')
                timings['input_quantize'] += (time.perf_counter() - start) * 1000
                start = time.perf_counter()
                self._check(self.npu.noe_load_tensor(self.job_id, i, packed.tobytes()), 'load_tensor')
                timings['input_transfer'] += (time.perf_counter() - start) * 1000
            start = time.perf_counter()
            ret = self.npu.noe_job_infer_sync(self.job_id, self.timeout_ms)
            self.last_native_ms = (time.perf_counter() - start) * 1000
            timings['npu_sync'] = self.last_native_ms
            self._check(ret, 'job_infer_sync')
            result = []
            for i, (desc, dtype) in enumerate(self.outputs):
                start = time.perf_counter()
                ret, data = self.npu.noe_get_tensor(self.job_id, self.api.NOE_TENSOR_TYPE_OUTPUT, i)
                self._check(ret, 'get_tensor')
                timings['output_transfer'] += (time.perf_counter() - start) * 1000
                start = time.perf_counter()
                if len(data) != desc.size:
                    raise ValueError('Output tensor byte size mismatch')
                value = np.frombuffer(data, dtype=dtype).astype(np.float32)
                if np.issubdtype(dtype, np.integer):
                    value = (value + desc.zero_point) / desc.scale
                if not np.isfinite(value).all():
                    raise ValueError('Non-finite output tensor')
                result.append(value)
                if self.capture_raw:
                    self.last_raw_outputs.append(bytes(data))
                timings['output_dequantize'] += (time.perf_counter() - start) * 1000
            timings['total'] = (time.perf_counter() - total_start) * 1000
            self.last_timings_ms = timings
            return result

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        if self.closed:
            return
        self.closed = True
        failures = []
        for name, arg in [('noe_clean_job', self.job_id), ('noe_unload_graph', self.graph_id),
                          ('noe_deinit_context', self.context)]:
            if arg is None or arg is False:
                continue
            try:
                ret = getattr(self.npu, name)(*(() if name == 'noe_deinit_context' else (arg,)))
                if ret != 0:
                    failures.append((name, ret))
            except Exception as error:
                failures.append((name, str(error)))
        if failures:
            raise RuntimeError(f'libnoe cleanup failures: {failures}')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def process_evidence():
    """Evidence from the running process, beyond an available provider list."""
    devices = []
    for fd in Path('/proc/self/fd').iterdir():
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        if '/dev/aipu' in target:
            devices.append(dict(fd=fd.name, target=target))
    libraries = sorted(set(line.split()[-1] for line in Path('/proc/self/maps').read_text().splitlines()
                           if any(s in line for s in ('libnoe', 'libaipu', 'libcompass'))))
    return dict(aipu_fds=devices, mapped_npu_libraries=libraries)
