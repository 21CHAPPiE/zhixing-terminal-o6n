"""Small reader for MediaPipe GraphProfile trace fields used in this audit.

Field numbers follow the official calculator_profile.proto (Apache-2.0).
Unknown fields are skipped; malformed/truncated protobuf data is rejected.
No generated profiler bindings are shipped in the installed MediaPipe wheel.
"""
from collections import defaultdict
from pathlib import Path
import numpy as np


def _varint(data, at):
    value = 0
    for shift in range(0, 70, 7):
        if at >= len(data):
            raise ValueError('Truncated protobuf varint')
        b = data[at]; at += 1
        value |= (b & 127) << shift
        if not b & 128:
            return value, at
    raise ValueError('Overlong protobuf varint')


def wire_fields(data):
    at = 0
    while at < len(data):
        tag, at = _varint(data, at)
        field, kind = tag >> 3, tag & 7
        if field == 0:
            raise ValueError('Invalid protobuf field zero')
        if kind == 0:
            value, at = _varint(data, at)
        elif kind in (1, 2, 5):
            if kind == 2:
                size, at = _varint(data, at)
            else:
                size = 8 if kind == 1 else 4
            if at + size > len(data):
                raise ValueError('Truncated protobuf field')
            value = data[at:at + size]; at += size
        else:
            raise ValueError(f'Unsupported protobuf wire type {kind}')
        yield field, value


def read_mediapipe_trace(path):
    events = []
    for field, trace in wire_fields(Path(path).read_bytes()):
        if field != 1:
            continue
        fields = list(wire_fields(trace))
        names = [x.decode() for f, x in fields if f == 3]
        for f, raw in fields:
            if f != 5:
                continue
            c = {k: v for k, v in wire_fields(raw) if k in (1, 2, 3, 4, 5, 8)}
            if c.get(3) != 2 or 4 not in c or 5 not in c:
                continue
            node = c.get(1, 0)
            if node >= len(names):
                raise ValueError('Trace node index exceeds calculator names')
            if c[5] < c[4]:
                raise ValueError('Negative trace duration')
            events.append(dict(node=names[node], duration_ms=(c[5]-c[4])/1000,
                               input_timestamp=c.get(2), thread=c.get(8)))
    return events


def stats(values):
    a = np.asarray(values, dtype=float)
    return dict(n=int(a.size), p50=float(np.percentile(a, 50)),
                p95=float(np.percentile(a, 95)), mean=float(a.mean())) if a.size else None


def summarize_trace(events):
    nodes = defaultdict(list)
    for event in events:
        nodes[event['node']].append(event['duration_ms'])
    return {name: stats(v) for name, v in nodes.items()}
