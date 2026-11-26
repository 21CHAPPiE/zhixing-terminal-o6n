#!/usr/bin/env python3
"""Fetch audited Model Hub artifacts without a local checkout or NPU access."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
ROOT = Path(__file__).resolve().parents[1]
def check(path, item):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    if path.stat().st_size != item['bytes'] or digest != item['sha256']:
        raise ValueError(f'Integrity check failed; file retained: {path}')
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('models', nargs='+', choices=['yolov8n', 'handpose'])
    args = parser.parse_args()
    catalog = json.loads((ROOT / 'config/models/vision-models.json').read_text())
    for item in catalog['files']:
        if item['model'] not in args.models:
            continue
        target = ROOT / item['destination']
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            partial = target.with_suffix(target.suffix + '.part')
            subprocess.run(['curl', '-fL', '--retry', '3', '--connect-timeout', '30',
                '--max-time', '900', '-C', '-', '-o', str(partial), item['url']], check=True)
            check(partial, item)
            partial.rename(target)
        check(target, item)
        print(item['destination'], 'SHA256 verified')
if __name__ == '__main__':
    main()
