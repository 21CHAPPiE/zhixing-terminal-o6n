#!/usr/bin/env python3
"""Real provider file edge cases. Run in isolated speech environment."""
import asyncio
import json
from pathlib import Path
import sys
import time
import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.local_speech.adapter import SpeechAdapter


async def main():
    out = ROOT/'.cache/phase-c1/edge-files'
    out.mkdir(parents=True,exist_ok=True)
    records = []
    asr = SpeechAdapter(timeout=300)
    source = asr.model_root/'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/test_wavs/noise2.wav'
    samples,rate = sf.read(source,dtype='float32')
    short = resample_poly(samples[:rate*5], 441, 320)
    sf.write(out/'short-stereo-22050.wav',np.column_stack([short,short]),22050)
    sf.write(out/'silence.wav',np.zeros(16000,dtype='float32'),16000)
    sf.write(out/'empty.wav',np.zeros(0,dtype='float32'),16000)
    sf.write(out/'too-long.wav',np.zeros(16000*181,dtype='float32'),16000)
    (out/'broken.wav').write_bytes(b'not a valid WAV')
    try:
        for name,expected in [('empty.wav','error'),('broken.wav','error'),('too-long.wav','error'),
                              ('silence.wav','silence'),('short-stereo-22050.wav','text')]:
            before=time.perf_counter()
            try:
                result=await asr.run('asr',input=str(out/name))
                assert expected != 'error'
                if expected=='silence': assert result['text']=='' and result['silence']
                else: assert result['text']
                record={'file':name,'pass':True,'result':result,'reference':None,
                        'accuracy_metric':None,'note':'Derived short crop has no separate reference; function only.'}
            except ValueError as e:
                assert expected=='error',str(e)
                record={'file':name,'pass':True,'error':str(e)}
            record['seconds']=time.perf_counter()-before
            records.append(record)
        # Cancel a real inference process and prove its PID is reaped.
        await asr.close()
        task=asyncio.create_task(asr.run('asr',input=str(source)))
        await asyncio.sleep(.1)
        process=asr.process
        assert process is not None
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass
        assert process.returncode is not None and asr.process is None
        records.append({'case':'real_worker_cancel','pass':True,'returncode':process.returncode})
    finally:await asr.close()
    (out.parent/'file-edge-results.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
    print(json.dumps(records,ensure_ascii=False,indent=2))


if __name__=='__main__':asyncio.run(main())
