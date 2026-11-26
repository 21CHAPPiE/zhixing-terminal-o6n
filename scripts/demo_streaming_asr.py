#!/usr/bin/env python3
"""One command: start one CPU model, rate-replay WAV, print events, clean up."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from replay_streaming_asr import replay
ROOT=Path(__file__).resolve().parents[1]


async def main(args):
    out=ROOT/'.cache/streaming-asr';out.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(prefix='demo-',dir=out) as temporary:
        ready=Path(temporary)/'ready.json';log=(out/'demo-service.log').open('w')
        process=subprocess.Popen([str(ROOT/'.tools/streaming-asr/venv/bin/python'),'-m','src.streaming_asr.server',
            '--model',args.model,'--port','0','--ready-file',str(ready)],cwd=ROOT,
            env={**os.environ,'ROCK5A_WS_TOKEN':'','ROCK5A_ALLOWED_ORIGINS':'http://127.0.0.1'},
            stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+15
            while not ready.exists() and time.monotonic()<deadline:
                if process.poll() is not None:raise RuntimeError('native model startup failed')
                await asyncio.sleep(.05)
            state=json.loads(ready.read_text())
            result=await replay(f"ws://127.0.0.1:{state['port']}",args.wav,True,True)
            (Path(args.output) if args.output else out/'demo-results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
            print(json.dumps({'final_text':result['text'],'ttfp_seconds':result['ttfp_wall_seconds'],
                'partial_before_eof':result['partial_before_audio_eof'],'mock':False},ensure_ascii=False))
            assert result['partial_before_audio_eof']
        finally:
            process.terminate()
            try:process.wait(5)
            except subprocess.TimeoutExpired:process.kill();process.wait(3)
            log.close()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('wav',nargs='?',default=str(ROOT/'.cache/phase-c1/zh-short-0.wav'))
    p.add_argument('--model',choices=['small','standard'],default='standard');p.add_argument('--output');asyncio.run(main(p.parse_args()))
