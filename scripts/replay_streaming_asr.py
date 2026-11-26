#!/usr/bin/env python3
"""Replay actual WAV at real-time rate; stream events printed before EOF.

Run with .tools/streaming-asr/venv/bin/python. No physical microphone/playback.
"""
import argparse
import asyncio
import json
from pathlib import Path
import struct
import time
import numpy as np
import soundfile as sf
import websockets


async def replay(url,wav,realtime=True,print_events=False):
    samples,rate=sf.read(wav,dtype='int16',always_2d=True)
    samples=np.round(samples.astype(np.float32).mean(axis=1)).astype('<i2')
    duration=len(samples)/rate
    events=[];state={'utterance':1,'seq':0,'finals':[]}
    started=time.perf_counter();cpu_start=time.process_time()
    async with websockets.connect(url,origin='http://127.0.0.1',compression=None,max_size=1024*1024) as ws:
        await ws.send(json.dumps({'type':'speech.control','payload':{'command':'start',
            'sample_rate':rate,'channels':1,'sample_format':'s16le'}}))
        ready=json.loads(await ws.recv());events.append(ready)
        state['utterance']=ready['payload']['utterance']
        started=time.perf_counter()
        async def receive():
            async for data in ws:
                ev=json.loads(data);ev['clientWallSeconds']=time.perf_counter()-started;events.append(ev)
                p=ev.get('payload',{})
                if p.get('event')=='reset':state['utterance']=p['utterance']
                if p.get('event')=='final':state['finals'].append(ev)
                if print_events:print(json.dumps(ev,ensure_ascii=False),flush=True)
        receiving=asyncio.create_task(receive())
        frame=max(1,round(rate*.08))
        # Send two seconds of actual rate-paced silence to measure endpointing,
        # not an instantaneous fake EOF flush. Source duration stays separate.
        combined=np.concatenate((samples,np.zeros(rate*2,dtype='<i2')))
        for offset in range(0,len(combined),frame):
            if realtime:
                await asyncio.sleep(max(0,started+offset/rate-time.perf_counter()))
            state['seq']+=1
            await ws.send(struct.pack('<II',state['utterance'],state['seq'])+combined[offset:offset+frame].tobytes())
            if not realtime:await asyncio.sleep(0)
        # Wait for natural endpoint; explicit EOF is a separately marked fallback.
        if not state['finals']:
            state['seq']+=1
            await ws.send(json.dumps({'type':'speech.control','seq':state['seq'],'payload':{'command':'end'}}))
        deadline=time.perf_counter()+5
        while not state['finals'] and time.perf_counter()<deadline:await asyncio.sleep(.01)
        await ws.close();await receiving
    partials=[e for e in events if e.get('payload',{}).get('event')=='partial' and e['payload'].get('text')]
    finals=state['finals'];nonempty=[e for e in finals if e['payload'].get('text')]
    final=nonempty[-1] if nonempty else (finals[-1] if finals else None)
    end_events=[e for e in events if e.get('payload',{}).get('event')=='speech_end'
                and final and e['payload']['utteranceId']==final['payload']['utteranceId']]
    decode=sum(e['payload'].get('decodeSeconds',0) for e in finals)
    result={'file':str(wav),'reference_duration':duration,'realtime_replay':realtime,
      'client_total_wall_seconds':time.perf_counter()-started,'client_cpu_seconds':time.process_time()-cpu_start,
      'model_load_seconds':ready['payload']['loadSeconds'],'partials':len(partials),
      'partial_before_audio_eof':bool(partials and partials[0]['payload']['audioTimeSeconds']<duration),
      'ttfp_audio_seconds':partials[0]['payload']['audioTimeSeconds'] if partials else None,
      'ttfp_wall_seconds':partials[0]['clientWallSeconds'] if partials else None,
      'partial_hz':len(partials)/duration,'text':' '.join(e['payload']['text'] for e in nonempty),
      'finals':len(finals),'decode_seconds':decode,'decode_rtf':decode/duration,
      'final_wall_seconds':final['clientWallSeconds'] if final else None,
      'eof_to_final_seconds':max(0,final['clientWallSeconds']-duration) if final else None,
      'speech_end_to_final_seconds':final['clientWallSeconds']-end_events[-1]['clientWallSeconds'] if end_events else None,
      'last_voice_to_final_seconds':final['clientWallSeconds']-final['payload']['lastVoiceAudioSeconds'] if final else None,
      'final_reason':final['payload'].get('reason') if final else None,
      'peak_rss_kib':max(e.get('payload',{}).get('peakRssKiB',0) for e in events),
      'events':events,'mock':False,'physical_audio_verified':False}
    return result


async def main(args):
    result=await replay(args.url,args.wav,not args.fast,True)
    if args.output:Path(args.output).write_text(json.dumps(result,ensure_ascii=False,indent=2))
    summary={k:v for k,v in result.items() if k!='events'}
    print(json.dumps({'summary':summary},ensure_ascii=False),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('wav');p.add_argument('--url',default='ws://127.0.0.1:8769')
    p.add_argument('--fast',action='store_true');p.add_argument('--output');asyncio.run(main(p.parse_args()))
