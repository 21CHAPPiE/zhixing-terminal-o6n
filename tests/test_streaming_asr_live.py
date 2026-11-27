"""Real online model + existing loopback gateway/Runtime/SDK. No real actions."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import time

import httpx
import pytest
import websockets

ROOT=Path(__file__).resolve().parents[1]
if not (ROOT/'tests/test_o6n_live_software_integration.py').exists():
    pytest.skip('需要原项目的实机联调夹具 tests/test_o6n_live_software_integration.py，不在本仓库中', allow_module_level=True)
spec=importlib.util.spec_from_file_location('o6n_stream_fixture',ROOT/'tests/test_o6n_live_software_integration.py')
base=importlib.util.module_from_spec(spec);spec.loader.exec_module(base)
local_stack=base.local_stack
pytestmark=pytest.mark.skipif(os.environ.get('O6N_RUN_STREAMING_MODELS')!='1',reason='explicit native models required')


@pytest.fixture
def streaming_stack(local_stack,tmp_path,monkeypatch):
    local_stack.control._allowed_origins.add(local_stack.base)
    local_stack.audio._allowed_origins.add(local_stack.base)
    ready=tmp_path/'asr-ready.json';log=(tmp_path/'asr.log').open('w')
    process=subprocess.Popen([str(ROOT/'.tools/streaming-asr/venv/bin/python'),'-m','src.streaming_asr.server',
        '--model','standard','--port','0','--ready-file',str(ready)],cwd=ROOT,
        env={**os.environ,'ROCK5A_WS_TOKEN':local_stack.control._auth_token,
             'ROCK5A_ALLOWED_ORIGINS':'http://127.0.0.1,'+local_stack.base},stdout=log,stderr=subprocess.STDOUT)
    port=None
    try:
        deadline=time.monotonic()+15
        while not ready.exists() and time.monotonic()<deadline:
            assert process.poll() is None,'ASR service exited'
            time.sleep(.05)
        state=json.loads(ready.read_text());port=state['port']
        monkeypatch.setenv('O6N_STREAMING_ASR','1')
        monkeypatch.setenv('O6N_STREAMING_ASR_WS_URL',f'ws://127.0.0.1:{port}')
        yield local_stack
    finally:
        process.terminate()
        try:process.wait(5)
        except subprocess.TimeoutExpired:process.kill();process.wait(3)
        log.close()
        if port:
            with socket.socket() as check:assert check.connect_ex(('127.0.0.1',port))!=0


def test_native_partial_final_sdk_confirmation_dedup_undo_and_cancel(streaming_stack):
    stack=streaming_stack
    with httpx.Client(trust_env=False) as client:
        state=client.get(stack.base+'/api/streaming-asr/health').json()
        assert state['ready'] and state['mock'] is False and state['hardware_verified'] is False
    result=subprocess.run(['node',str(ROOT/'tests/software-integration/streaming_asr_roundtrip.mjs'),
        stack.ws+'/ws/control',stack.ws+'/ws/asr',str(ROOT/'.cache/phase-c1/zh-short-0.wav')],
        cwd=ROOT,capture_output=True,text=True,timeout=35)
    assert result.returncode==0,result.stdout+result.stderr
    evidence=json.loads(result.stdout.strip().splitlines()[-1]);assert evidence['passed']
    (ROOT/'.cache/streaming-asr/sdk-integration.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2))


def test_actual_stream_limit_reset_and_out_of_order(streaming_stack):
    async def run():
        connections=[]
        try:
            for _ in range(2):
                ws=await websockets.connect(streaming_stack.ws+'/ws/asr',origin='http://127.0.0.1')
                await ws.send(json.dumps({'type':'speech.control','payload':{'command':'start','sample_rate':16000}}))
                assert json.loads(await ws.recv())['payload']['event']=='ready';connections.append(ws)
            async with websockets.connect(streaming_stack.ws+'/ws/asr',origin='http://127.0.0.1') as third:
                assert json.loads(await third.recv())['payload']['errorCode']=='asr_busy'
            first=connections[0]
            await first.send(json.dumps({'type':'speech.control','seq':1,'payload':{'command':'cancel'}}))
            assert json.loads(await first.recv())['payload']['event']=='cancel'
            reset=json.loads(await first.recv());assert reset['payload']['event']=='reset'
            await first.send(json.dumps({'type':'speech.control','seq':1,'payload':{'command':'end'}}))
            assert json.loads(await first.recv())['payload']['errorCode']=='duplicate_or_old_control'
            await first.send(json.dumps({'type':'speech.control','seq':3,'payload':{'command':'reset'}}))
            assert json.loads(await first.recv())['payload']['event']=='reset'
        finally:
            for ws in connections:await ws.close()
    asyncio.run(run())


def test_actual_headless_browser_partial_visible_before_final(streaming_stack):
    spec=importlib.util.spec_from_file_location('stream_browser_check',ROOT/'tests/software-integration/streaming_browser_check.py')
    browser=importlib.util.module_from_spec(spec);spec.loader.exec_module(browser)
    result=asyncio.run(browser.check_browser(streaming_stack.base,ROOT/'.cache/phase-c1/zh-short-0.wav',
                                            ROOT/'.cache/streaming-asr'))
    assert result['passed']
    assert streaming_stack.runtime.intent_resolver.call_count==1  # partial UI never resolves an intent
