#!/usr/bin/env python3
"""Exclusive, logged x86/Python3.10 CixBuilder experiments; NEVER a board tool."""
import argparse
import configparser
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import time

BUILDER_CLI_VERSION = '6.1.3407'
BUILDER_DISTRIBUTION_VERSION = '6.1.3407.2'


def record_progress(folder, state):
    state={**state,'time':time.time(),'runner_pid':os.getpid()}
    path=folder/'progress.json';temporary=folder/'progress.json.tmp'
    temporary.write_text(json.dumps(state,indent=2)+'\n');temporary.replace(path)
    with (folder/'progress.jsonl').open('a') as f:f.write(json.dumps(state)+'\n')


def process_group_rss_kb(group):
    total=0
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():continue
        try:
            if os.getpgid(int(entry.name))!=group:continue
            status=(entry/'status').read_text()
            match=re.search(r'^VmRSS:\s+(\d+)',status,re.M)
            if match:total+=int(match[1])
        except (OSError,ProcessLookupError):continue
    return total


def run_compile(command, cwd, log, timeout, progress):
    """Own a new process group; timeouts never signal unrelated jobs."""
    start=time.monotonic();peak=0
    with subprocess.Popen(command,cwd=cwd,stdout=log,stderr=subprocess.STDOUT,start_new_session=True) as process:
        progress(process.pid)
        while process.poll() is None:
            peak=max(peak,process_group_rss_kb(process.pid))
            if time.monotonic()-start>=timeout:
                try:os.killpg(process.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    try:os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    process.wait(timeout=15)
                return dict(exit_code=124,error='bounded compile timeout',job_pid=process.pid,job_pgid=process.pid,peak_process_group_rss_kb=peak)
            time.sleep(.5)
        return dict(exit_code=process.returncode,job_pid=process.pid,job_pgid=process.pid,peak_process_group_rss_kb=peak)


def read_builder_metadata(distribution_name=None):
    """Use the installed CLI owner's real distribution name, not a guessed alias."""
    if distribution_name is None:
        owners = set()
        for distribution in metadata.distributions():
            if any(ep.group == 'console_scripts' and ep.name == 'cixbuild'
                   for ep in distribution.entry_points):
                name = distribution.metadata.get('Name')
                if not name:
                    raise RuntimeError('cixbuild entry point has no distribution Name')
                owners.add(name)
        if len(owners) > 1:
            raise RuntimeError('Ambiguous cixbuild distributions; inspect metadata and pass --builder-distribution')
        distribution_name = (next(iter(owners)) if owners else
                             metadata.distribution('CixBuilder').metadata.get('Name'))
    if not distribution_name:
        raise RuntimeError('Builder distribution name is missing')
    return dict(distribution_name=distribution_name,
                distribution_version=metadata.version(distribution_name))


def builder_version_matches(cli_output, distribution_version, returncode=0):
    # CLI omits wheel patch revision: "version: 6.1.3407" is expected.
    # Keep a digit boundary so another build such as 6.1.34070 cannot match.
    cli_matches = re.search(r'(?<![\d.])' + re.escape(BUILDER_CLI_VERSION) + r'(?!\d)', cli_output)
    return bool(returncode == 0 and cli_matches and
                distribution_version == BUILDER_DISTRIBUTION_VERSION)


def sha(path):
    hasher = hashlib.sha256()  # hashlib.file_digest is unavailable on Python 3.10.
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024*1024), b''):
            hasher.update(block)
    return hasher.hexdigest()


def validate_host(machine=None, version=None):
    machine = platform.machine() if machine is None else machine
    version = sys.version_info[:2] if version is None else version
    if machine not in ('x86_64', 'AMD64') or tuple(version) != (3, 10):
        raise RuntimeError('Requires x86_64 and Python 3.10; do not run Builder on O6N')


def verify_manifest(root):
    manifest = json.loads((root/'manifest.json').read_text())
    for name, expected in manifest['files'].items():
        path = root/name
        if not path.is_file() or sha(path) != expected['sha256']:
            raise ValueError('Package hash mismatch: '+name)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--package', type=Path, default=Path(__file__).resolve().parent)
    ap.add_argument('--out', type=Path, default=Path('compile-runs'))
    ap.add_argument('--timeout', type=int, default=14400)
    ap.add_argument('--builder-distribution', help='Actual installed distribution Name; otherwise discover cixbuild entry point owner')
    ap.add_argument('--timed-run-script',type=Path,help='Existing v100 timed_run.sh, used once per variant')
    args = ap.parse_args()
    validate_host()
    if args.timeout <= 0:
        raise ValueError('Positive bounded timeout required')
    root = args.package.resolve(); verify_manifest(root)
    compiler = shutil.which('cixbuild')
    if not compiler:
        raise RuntimeError('Matching official CixBuilder must be installed in isolated x86 environment')
    args.out.mkdir(parents=True, exist_ok=False)
    ver = subprocess.run([compiler, '-v'], capture_output=True, text=True, timeout=30)
    (args.out/'cixbuild-version.log').write_text(ver.stdout+'\n'+ver.stderr)
    identity = dict(cli_output=ver.stdout+'\n'+ver.stderr, cli_exit_code=ver.returncode,
                    expected_cli_version=BUILDER_CLI_VERSION,
                    expected_distribution_version=BUILDER_DISTRIBUTION_VERSION,
                    python_executable=sys.executable, compiler=compiler, accepted=False)
    try:
        identity.update(read_builder_metadata(args.builder_distribution))
    except Exception as error:
        identity['metadata_error'] = str(error)
        (args.out/'builder-version.json').write_text(json.dumps(identity, indent=2)+'\n')
        raise RuntimeError('Cannot verify Builder package metadata; no compilation attempted') from error
    identity['accepted'] = builder_version_matches(identity['cli_output'], identity['distribution_version'], ver.returncode)
    (args.out/'builder-version.json').write_text(json.dumps(identity, indent=2)+'\n')
    if not identity['accepted']:
        raise RuntimeError('Expected CLI 6.1.3407 AND package metadata 6.1.3407.2; retained evidence, no compilation attempted')
    summaries = []
    for source in sorted((root/'cfg').glob('v*.cfg')):
        run = args.out/source.stem; run.mkdir(exist_ok=False)
        (run/'cixbuild-version.log').write_text(ver.stdout+'\n'+ver.stderr)
        (run/'builder-version.json').write_text(json.dumps(identity, indent=2)+'\n')
        for folder in ['model', 'datasets']:
            (run/folder).symlink_to(root/folder, target_is_directory=True)
        cfg = run/'build.cfg'; shutil.copy2(source, cfg)
        parser = configparser.ConfigParser(); parser.read(cfg)
        inputs = [cfg, root/parser['Parser']['input_model'], root/parser['Optimizer']['calibration_data']]
        row = dict(variant=source.stem, command=[compiler, 'build.cfg'],
                   input_sha256={str(p): sha(p) for p in inputs}, mock=False,
                   python=sys.version, host=platform.machine(), builder_version=ver.stdout+ver.stderr,
                   builder_identity=identity)
        start = time.monotonic()
        command=[compiler,'build.cfg'];log_path=run/'build.log'
        if args.timed_run_script:
            command=['bash',str(args.timed_run_script.resolve()),str((run/'build.log').resolve()),*command]
            log_path=run/'timed-run-launcher.log'
        with log_path.open('w') as log:
            row.update(run_compile(command,run.resolve(),log,args.timeout,
                lambda pid:record_progress(args.out,dict(state='running',variant=source.stem,job_pid=pid,job_pgid=pid,timeout_seconds=args.timeout))))
        artifacts = list(run.rglob('*.cix'))
        row.update(wall_s=time.monotonic()-start,
                   outputs={str(p.relative_to(run)): sha(p) for p in artifacts},
                   passed=row['exit_code'] == 0 and bool(artifacts))
        (run/'result.json').write_text(json.dumps(row, indent=2)+'\n')
        summaries.append(row)
        record_progress(args.out,dict(state='variant_finished',variant=source.stem,exit_code=row['exit_code'],passed=row['passed']))
    (args.out/'summary.json').write_text(json.dumps(summaries, indent=2)+'\n')
    record_progress(args.out,dict(state='finished',variants=len(summaries),all_passed=bool(summaries) and all(x['passed'] for x in summaries)))
    # Unsupported precision/config variants remain FAIL with original logs.
    return 0 if summaries and all(x['passed'] for x in summaries) else 1


if __name__ == '__main__':
    sys.exit(main())
