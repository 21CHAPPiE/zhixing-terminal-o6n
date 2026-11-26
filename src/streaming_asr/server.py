"""Loopback-only native streaming ASR service. No business actions or devices."""
import argparse
import asyncio
import contextlib
import hmac
import json
import os
from pathlib import Path
import resource
import secrets
import signal
import struct
import sys
import time
from urllib.parse import urlparse,parse_qs

import websockets
from src.streaming_asr.engine import Engine,Session


class StreamingServer:
    def __init__(self,engine,max_sessions=2,token=''):
        self.engine=engine;self.max_sessions=max_sessions;self.token=token;self.sessions=set()

    async def handle(self,ws,path=None):
        query=parse_qs(urlparse(ws.path).query)
        origin=ws.request_headers.get('Origin','')
        allowed={x.strip() for x in os.environ.get('ROCK5A_ALLOWED_ORIGINS','').split(',') if x.strip()}
        if (self.token and not hmac.compare_digest(query.get('token',[''])[0],self.token)) or (
            origin and origin not in allowed and urlparse(origin).hostname not in ('127.0.0.1','localhost','::1')):
            await ws.close(1008,'unauthorized');return
        if len(self.sessions)>=self.max_sessions:
            await ws.send(json.dumps({'type':'error','payload':{'errorCode':'asr_busy','mock':False}}))
            await ws.close(1013,'asr_busy');return
        self.sessions.add(ws);session=None
        try:
            initial=json.loads(await asyncio.wait_for(ws.recv(),10))
            if initial.get('type')!='speech.control' or initial.get('payload',{}).get('command')!='start':
                raise ValueError('start_required')
            p=initial['payload']
            if p.get('sample_format','s16le')!='s16le' or p.get('channels',1)!=1:
                raise ValueError('mono_s16le_required')
            session=Session(self.engine,secrets.token_hex(12),int(p.get('sample_rate',16000)))
            await ws.send(json.dumps(session.event('ready',backend=self.engine.backend,
                loadSeconds=self.engine.load_seconds,maxSessions=self.max_sessions),ensure_ascii=False))
            while True:
                try:message=await asyncio.wait_for(ws.recv(),15)
                except asyncio.TimeoutError:
                    await ws.send(json.dumps(session.event('error',errorCode='session_idle_timeout')));break
                if isinstance(message,bytes):
                    if len(message)<10:events=[session.event('error',errorCode='invalid_binary_header')]
                    else:
                        utterance,seq=struct.unpack('<II',message[:8])
                        with contextlib.redirect_stdout(sys.stderr):events=session.frame(message[8:],seq,utterance)
                else:
                    command=json.loads(message)
                    if command.get('type')!='speech.control':raise ValueError('invalid_control')
                    with contextlib.redirect_stdout(sys.stderr):
                        events=session.control(command.get('payload',{}).get('command'),int(command.get('seq',0)))
                for event in events:
                    event['payload']['peakRssKiB']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    await ws.send(json.dumps(event,ensure_ascii=False))
        except websockets.ConnectionClosed:pass
        except (ValueError,TypeError,KeyError,json.JSONDecodeError) as error:
            event=session.event('error',errorCode='invalid_request') if session else {'type':'error','payload':{'errorCode':'invalid_start'}}
            try:await ws.send(json.dumps(event));await ws.close(1008,'invalid_request')
            except websockets.ConnectionClosed:pass
        except Exception:
            import traceback
            traceback.print_exc(file=sys.stderr)
            try:await ws.send(json.dumps(session.event('error',errorCode='engine_failure')));await ws.close(1011,'engine_failure')
            except Exception:pass
        finally:self.sessions.discard(ws)


async def serve(args):
    if args.host not in ('127.0.0.1','::1','localhost'):raise ValueError('loopback_host_required')
    with contextlib.redirect_stdout(sys.stderr):engine=Engine(args.model,args.chunk)
    handler=StreamingServer(engine,args.max_sessions,os.environ.get('ROCK5A_WS_TOKEN',''))
    stopped=asyncio.Event();loop=asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):loop.add_signal_handler(sig,stopped.set)
    async with websockets.serve(handler.handle,args.host,args.port,max_size=65536,max_queue=8,
                               compression=None,ping_interval=10,ping_timeout=10) as server:
        port=server.sockets[0].getsockname()[1]
        ready={'ready':True,'mock':False,'backend':args.model,'port':port,'pid':os.getpid(),
               'model_load_seconds':engine.load_seconds,'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
        if args.ready_file:Path(args.ready_file).write_text(json.dumps(ready))
        print(json.dumps(ready),flush=True)
        await stopped.wait()


def main():
    p=argparse.ArgumentParser();p.add_argument('--model',choices=['small','standard','paraformer'],default='small')
    p.add_argument('--chunk',type=int,choices=[8,10],default=10);p.add_argument('--host',default='127.0.0.1')
    p.add_argument('--port',type=int,default=8769);p.add_argument('--max-sessions',type=int,default=2)
    p.add_argument('--ready-file');asyncio.run(serve(p.parse_args()))


if __name__=='__main__':main()
