#!/usr/bin/env python3
"""Real rate-paced silence/noise checks, no physical audio or business actions."""
import asyncio,json,os,subprocess,tempfile,time
from pathlib import Path
import numpy as np
import soundfile as sf
from replay_streaming_asr import replay
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'.cache/streaming-asr'

async def main():
    folder=OUT/'samples';folder.mkdir(exist_ok=True)
    sf.write(folder/'silence.wav',np.zeros(48000,np.float32),16000,subtype='PCM_16')
    sf.write(folder/'white-noise.wav',np.random.default_rng(123).normal(0,.006,48000),16000,subtype='PCM_16')
    log=(OUT/'conditions-service.log').open('w');rows=[]
    with tempfile.TemporaryDirectory(dir=OUT) as temp:
        ready=Path(temp)/'ready.json'
        p=subprocess.Popen([str(ROOT/'.tools/streaming-asr/venv/bin/python'),'-m','src.streaming_asr.server',
            '--model','standard','--port','0','--ready-file',str(ready)],cwd=ROOT,
            env={**os.environ,'ROCK5A_WS_TOKEN':'','ROCK5A_ALLOWED_ORIGINS':'http://127.0.0.1'},stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+15
            while not ready.exists() and time.monotonic()<deadline:
                if p.poll() is not None:raise RuntimeError('startup failed')
                await asyncio.sleep(.05)
            port=json.loads(ready.read_text())['port']
            for name in ['silence','white-noise']:
                result=await replay(f'ws://127.0.0.1:{port}',folder/(name+'.wav'))
                if name=='silence':assert result['text']=='' and result['partials']==0
                assert not any(e['payload']['event']=='error' for e in result['events'])
                rows.append(result)
                print(name,'actual text:',repr(result['text']),'partials:',result['partials'],flush=True)
            (OUT/'conditions-results.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2))
        finally:
            p.terminate()
            try:p.wait(5)
            except subprocess.TimeoutExpired:p.kill();p.wait(3)
            log.close()

if __name__=='__main__':asyncio.run(main())
