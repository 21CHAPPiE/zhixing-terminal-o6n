"""Headless Chromium CDP driver; real built Vue UI, WAV input, no audio output.

Used by test_streaming_asr_live.py after native model/gateway startup.
"""
import asyncio
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import httpx
import websockets


async def check_browser(base,wav,out):
    with tempfile.TemporaryDirectory(prefix='chromium-',dir=out) as profile:
        log=(out/'chromium.log').open('w')
        process=subprocess.Popen(['/usr/bin/chromium','--headless=new','--disable-gpu',
            '--no-first-run','--no-default-browser-check','--disable-extensions',
            '--disable-background-timer-throttling','--disable-backgrounding-occluded-windows','--disable-renderer-backgrounding',
            '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0',
            '--window-size=1280,1100','--user-data-dir='+profile,'about:blank'],
            stdout=log,stderr=subprocess.STDOUT,env={**os.environ,'XDG_CACHE_HOME':str(out/'browser-cache')})
        try:
            active=Path(profile)/'DevToolsActivePort'
            deadline=time.monotonic()+15
            while not active.exists() and time.monotonic()<deadline:
                if process.poll() is not None:raise RuntimeError('Chromium exited; see chromium.log')
                await asyncio.sleep(.1)
            port=int(active.read_text().splitlines()[0])
            with httpx.Client(trust_env=False) as http:
                target=next(t for t in http.get(f'http://127.0.0.1:{port}/json/list').json() if t['type']=='page')
            async with websockets.connect(target['webSocketDebuggerUrl'],max_size=16*1024*1024) as cdp:
                seq=0; console=[]
                async def send(method,params=None):
                    nonlocal seq
                    seq+=1;request=seq
                    await cdp.send(json.dumps({'id':request,'method':method,'params':params or {}}))
                    while True:
                        response=json.loads(await asyncio.wait_for(cdp.recv(),15))
                        if response.get('method') in ('Runtime.exceptionThrown','Runtime.consoleAPICalled','Log.entryAdded'):
                            console.append(response)
                            (out/'browser-console.json').write_text(json.dumps(console,ensure_ascii=False,indent=2))
                        if response.get('id')==request:
                            if 'error' in response:raise RuntimeError(str(response['error']))
                            return response.get('result',{})
                async def evaluate(expression):
                    result=await send('Runtime.evaluate',{'expression':expression,'returnByValue':True})
                    if 'exceptionDetails' in result:raise RuntimeError(str(result['exceptionDetails']))
                    return result.get('result',{}).get('value')
                await send('Runtime.enable');await send('Log.enable');await send('Page.enable');await send('Page.bringToFront');await send('Emulation.setFocusEmulationEnabled',{'enabled':True});await send('Page.navigate',{'url':base+'/guxian/'})
                deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if await evaluate("(document.body?.innerText || '').includes('流式识别已连接') && (document.body?.innerText || '').includes('助手协议已连接')"):break
                    await asyncio.sleep(.1)
                else:
                    body=await evaluate("document.body?.innerText || ''")
                    (out/'browser-error-body.txt').write_text(body)
                    raise RuntimeError('Vue terminal/streaming health did not become ready')
                await evaluate("window.__streamObserved=[]; window.__streamStart=performance.now(); new MutationObserver(()=>{const text=Array.from(document.querySelectorAll('p')).map(e=>e.innerText).filter(t=>t.startsWith('识别中：')||t.startsWith('最终结果：')); for(const t of text){if(!window.__streamObserved.some(e=>e.text===t))window.__streamObserved.push({text:t,wallSeconds:(performance.now()-window.__streamStart)/1000})}}).observe(document.body,{subtree:true,childList:true,characterData:true}); true")
                doc=await send('DOM.getDocument');node=await send('DOM.querySelector',{'nodeId':doc['root']['nodeId'],'selector':'input[type=file]'})
                assert node['nodeId']
                await send('DOM.setFileInputFiles',{'nodeId':node['nodeId'],'files':[str(wav)]})
                partial_captured=False
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    events=await evaluate('window.__streamObserved')
                    (out/'browser-observed-latest.json').write_text(json.dumps(events,ensure_ascii=False,indent=2))
                    if not partial_captured and any(e['text'].startswith('识别中：') for e in events):
                        screenshot=await send('Page.captureScreenshot',{'format':'png'})
                        (out/'browser-partial.png').write_bytes(base64.b64decode(screenshot['data']));partial_captured=True
                    if any(e['text'].startswith('最终结果：') for e in events):break
                    await asyncio.sleep(.05)
                else:
                    (out/'browser-final-error-body.txt').write_text(await evaluate("document.body?.innerText || ''"))
                    state=await evaluate("(()=>{const v=document.querySelector('#rock5a-terminal-app')?.__vue__;return v?{status:v.localSpeechStatus,partial:v.streamingPartial,final:v.streamingFinal,streaming:v.voice?._streamingEnabled,fileToken:v.voice?._streamFileToken,client:v.voice?._streamingClient?{sequence:v.voice._streamingClient.lastSequence,lastFinal:v.voice._streamingClient.lastFinal,sessionId:v.voice._streamingClient.sessionId}:null}:null})()")
                    (out/'browser-final-error-state.json').write_text(json.dumps(state,ensure_ascii=False,indent=2))
                    raise RuntimeError('no real final visible in browser')
                assert partial_captured
                first=next(e for e in events if e['text'].startswith('识别中：'))
                final=next(e for e in events if e['text'].startswith('最终结果：'))
                assert first['wallSeconds']<final['wallSeconds'] and first['wallSeconds']<3.6
                screenshot=await send('Page.captureScreenshot',{'format':'png'})
                (out/'browser-final.png').write_bytes(base64.b64decode(screenshot['data']))
                evidence={'passed':True,'browser':'system Chromium headless','events':events,
                    'partial_visible_before_final':True,'physical_display_verified':False,
                    'physical_microphone_verified':False,'physical_playback_verified':False}
                (out/'browser-results.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
                await send('Page.navigate',{'url':'about:blank'})
                return evidence
        finally:
            if process.poll() is None:
                process.terminate()
                try:process.wait(5)
                except subprocess.TimeoutExpired:process.kill();process.wait(3)
            log.close()
