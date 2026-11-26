#!/usr/bin/env python3
"""Same-corpus, rate-paced native streaming evaluation and concurrency probe."""
import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata

from opencc import OpenCC
from replay_streaming_asr import replay
ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'.cache/streaming-asr'
CC=OpenCC('t2s')


def normalize(text):
    text=CC.convert(unicodedata.normalize('NFKC',text)).lower()
    return ''.join(c for c in text if not unicodedata.category(c).startswith(('P','Z','S')))


def edit(left,right):
    row=list(range(len(right)+1))
    for i,a in enumerate(left,1):
        nxt=[i]
        for j,b in enumerate(right,1):nxt.append(min(nxt[-1]+1,row[j]+1,row[j-1]+(a!=b)))
        row=nxt
    return row[-1]


def samples():
    refs=json.loads((ROOT/'.cache/phase-c1/tts-results.json').read_text())
    mrefs=json.loads((ROOT/'.cache/phase-c1/melo-results.json').read_text())
    rows=[]
    for name in ['zh-short','zh-numbers','mixed']:
        r=next(x for x in refs if x['sample']==name and x['repeat']==0)
        rows.append({'path':r['output'],'reference':r['text'],'kind':'synthetic','auditory_human_review':False})
    for name in ['zh-short','zh-numbers']:
        r=next(x for x in mrefs if x['sample']==name and x['repeat']==0)
        rows.append({'path':r['output'],'reference':r['text'],'kind':'synthetic','auditory_human_review':False})
    rows+=json.loads((OUT/'human-samples.json').read_text())
    negative=json.loads((OUT/'negative-reference.json').read_text())
    rows.append({'path':str(OUT/'samples/negative.wav'),'reference':negative['text'],
                 'kind':'synthetic','auditory_human_review':False})
    return rows


def cpu_seconds(pid):
    fields=Path(f'/proc/{pid}/stat').read_text().split()
    return (int(fields[13])+int(fields[14]))/os.sysconf('SC_CLK_TCK')


async def benchmark(tag,repeats):
    backend='paraformer' if tag.startswith('paraformer') else tag
    chunk=8 if tag=='paraformer-480' else 10
    env=ROOT/('.tools/streaming-asr/funasr-venv/bin/python' if backend=='paraformer'
              else '.tools/streaming-asr/venv/bin/python')
    log=(OUT/f'{tag}-service.log').open('w');records=[]
    with tempfile.TemporaryDirectory(prefix='service-',dir=OUT) as work:
        ready_file=Path(work)/'ready.json'
        process=subprocess.Popen([str(env),'-m','src.streaming_asr.server','--model',backend,
            '--chunk',str(chunk),'--port','0','--ready-file',str(ready_file)],cwd=ROOT,
            env={**os.environ,'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','PYTHONDONTWRITEBYTECODE':'1'},
            stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.perf_counter()+120
            while not ready_file.exists() and time.perf_counter()<deadline:
                if process.poll() is not None:raise RuntimeError(f'{tag} exited {process.returncode}; see service log')
                await asyncio.sleep(.1)
            ready=json.loads(ready_file.read_text());url=f"ws://127.0.0.1:{ready['port']}"
            (OUT/f'{tag}-startup.json').write_text(json.dumps(ready,indent=2))
            for sample in samples():
                for repeat in range(repeats):
                    before=cpu_seconds(process.pid)
                    result=await replay(url,sample['path'])
                    left,right=normalize(sample['reference']),normalize(result['text'])
                    result.update(model=tag,repeat=repeat,reference=sample['reference'],kind=sample['kind'],
                        auditory_human_review=False,cer=edit(left,right)/len(left),errors=edit(left,right),reference_units=len(left),
                        server_cpu_seconds=cpu_seconds(process.pid)-before)
                    result['server_cpu_percent']=result['server_cpu_seconds']/result['client_total_wall_seconds']*100
                    normalized=normalize(result['text'])
                    result['numbers_correct']=None if '一百二十三点五' not in sample['reference'] else (
                        '一百二十三点五' in result['text'] or '123.5' in result['text'] or '一百二十三点五' in normalized)
                    result['unit_correct']=None if '米' not in sample['reference'] else '米' in normalized
                    result['negation_correct']=None if '不要' not in sample['reference'] else '不要' in normalized
                    result['business_keywords_correct']=None if '闸门' not in sample['reference'] else (
                        '闸门' in normalized and '打开' in normalized)
                    records.append(result)
                    (OUT/f'{tag}-results.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
                    summary={k:v for k,v in result.items() if k!='events'}
                    print(json.dumps(summary,ensure_ascii=False),flush=True)
            # Two simultaneous native stream states on the same loaded model.
            concurrent=await asyncio.gather(*(replay(url,s['path']) for s in samples()[:2]))
            (OUT/f'{tag}-concurrency.json').write_text(json.dumps(concurrent,ensure_ascii=False,indent=2))
            fields=[k for k in records[0] if k!='events']
            with (OUT/f'{tag}-results.csv').open('w') as f:
                writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');writer.writeheader();writer.writerows(records)
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(10)
                except subprocess.TimeoutExpired:process.kill();process.wait(3)
            log.close()


async def main(args):
    OUT.mkdir(exist_ok=True,parents=True)
    (OUT/'samples.json').write_text(json.dumps(samples(),ensure_ascii=False,indent=2))
    failed=[]
    for model in args.models:
        try:
            await benchmark(model,args.repeats)
            (OUT/f'{model}-status.json').write_text(json.dumps({'passed':True}))
        except Exception as exc:
            import traceback;traceback.print_exc()
            (OUT/f'{model}-failure.txt').write_text(type(exc).__name__+': '+str(exc))
            (OUT/f'{model}-status.json').write_text(json.dumps({'passed':False,'error':str(exc)}))
            failed.append(model)
    if failed:raise SystemExit(1)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--models',nargs='+',default=['small','standard'])
    p.add_argument('--repeats',type=int,default=3);asyncio.run(main(p.parse_args()))
