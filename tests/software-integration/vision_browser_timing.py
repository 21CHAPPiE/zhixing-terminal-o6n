"""Actual built Vue + same-origin WS timing, with control permanently disabled."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import httpx
import websockets


async def measure(base, out, publish, count=32):
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(prefix='vision-chromium-',dir=out) as profile:
        log=(out/'chromium.log').open('w')
        process=subprocess.Popen(['/usr/bin/chromium','--headless=new','--disable-gpu',
            '--no-first-run','--no-default-browser-check','--disable-extensions',
            '--disable-background-timer-throttling','--disable-backgrounding-occluded-windows',
            '--disable-renderer-backgrounding','--remote-debugging-address=127.0.0.1',
            '--remote-debugging-port=0','--window-size=1280,1100','--user-data-dir='+profile,'about:blank'],
            stdout=log,stderr=subprocess.STDOUT,env={**os.environ,'XDG_CACHE_HOME':str(out/'browser-cache')})
        try:
            active=Path(profile)/'DevToolsActivePort';deadline=time.monotonic()+15
            while not active.exists() and time.monotonic()<deadline:
                if process.poll() is not None:raise RuntimeError('Chromium exited')
                await asyncio.sleep(.05)
            port=int(active.read_text().splitlines()[0])
            with httpx.Client(trust_env=False) as http:
                target=next(t for t in http.get(f'http://127.0.0.1:{port}/json/list').json() if t['type']=='page')
            async with websockets.connect(target['webSocketDebuggerUrl'],max_size=16*1024*1024) as ws:
                seq=0
                async def send(method,params=None):
                    nonlocal seq
                    seq+=1;current=seq;await ws.send(json.dumps({'id':seq,'method':method,'params':params or {}}))
                    while True:
                        msg=json.loads(await asyncio.wait_for(ws.recv(),15))
                        if msg.get('id')==current:
                            if 'error' in msg:raise RuntimeError(str(msg['error']))
                            return msg.get('result',{})
                async def evaluate(expression):
                    r=await send('Runtime.evaluate',{'expression':expression,'returnByValue':True})
                    if 'exceptionDetails' in r:raise RuntimeError(str(r['exceptionDetails']))
                    return r.get('result',{}).get('value')
                await send('Page.enable');await send('Page.bringToFront')
                await send('Emulation.setFocusEmulationEnabled',{'enabled':True})
                await send('Page.navigate',{'url':base+'/guxian/'})
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if await evaluate("document.querySelector('#rock5a-terminal-app')?.__vue__?.interaction?.protocolReady === true"):break
                    await asyncio.sleep(.05)
                else:raise RuntimeError('Vue/Runtime not ready')
                clocks=[]
                for _ in range(10):
                    a=time.perf_counter()*1000;b=await evaluate('performance.now()');c=time.perf_counter()*1000
                    clocks.append(dict(rtt_ms=c-a,offset_ms=(a+c)/2-b))
                clock=min(clocks,key=lambda r:r['rtt_ms'])
                await evaluate("""(()=>{
                    const vm=document.querySelector('#rock5a-terminal-app').__vue__;
                    window.__visionTiming=[];
                    window.__visionUnsub=vm.terminalSession.subscribe('gesture',payload=>{
                      if(!payload.shadow_probe)return;
                      const entry={probe:payload.shadow_probe,receive:performance.now(),
                        sent:payload.shadow_sent_monotonic_ms,start:payload.shadow_frame_start_ms};
                      window.__visionTiming.push(entry);
                      vm.$nextTick(()=>{
                        entry.dom=performance.now();
                        entry.label=document.querySelector('.cursor-label')?.textContent;
                        entry.controlEnabled=vm.interaction.cursor?.controlEnabled;
                        requestAnimationFrame(()=>requestAnimationFrame(()=>{entry.frameBoundary=performance.now()}));
                      });
                    });return true;})()""")
                records=[]
                for index in range(count):
                    record=publish(index)
                    deadline=time.monotonic()+3
                    while time.monotonic()<deadline:
                        found=await evaluate(f"window.__visionTiming.find(x=>x.probe==='vision-shadow-{index}' && x.frameBoundary)")
                        if found:break
                        await asyncio.sleep(.005)
                    else:raise RuntimeError(f'No gesture DOM update for frame {index}')
                    assert found['label']==f'vision-shadow-{index}' and found['controlEnabled'] is False
                    found.update(record)
                    found['ws_receive_ms']=found['receive']+clock['offset_ms']-found['sent']
                    found['vue_dom_ms']=found['dom']-found['receive']
                    found['dom_to_frame_boundary_ms']=found['frameBoundary']-found['dom']
                    found['file_to_dom_ms']=found['dom']+clock['offset_ms']-found['start']
                    found['file_to_frame_boundary_ms']=found['frameBoundary']+clock['offset_ms']-found['start']
                    records.append(found)
                await evaluate('window.__visionUnsub();true')
                result=dict(records=records,clock_calibration=clock,
                    clock_uncertainty_ms=clock['rtt_ms']/2,control_enabled=False,
                    actual_built_vue=True,physical_display=False,
                    note='Actual file inference -> Runtime/WS -> Vue DOM; cursor hidden for safety. Two RAF is a headless frame boundary, not physical display latency.')
                (out/'browser-timing.json').write_text(json.dumps(result,indent=2)+'\n')
                return result
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(5)
                except subprocess.TimeoutExpired:process.kill();process.wait(3)
            log.close()
