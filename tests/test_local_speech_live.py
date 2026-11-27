"""Explicit heavyweight offline-model integration. O6N_RUN_SPEECH_MODELS=1 required."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import httpx
import numpy as np
import pytest
import websockets
from src.audio_ws_stream import resample_to_int16

ROOT = Path(__file__).resolve().parents[1]
if not (ROOT/'tests/test_o6n_live_software_integration.py').exists():
    pytest.skip('需要原项目的实机联调夹具 tests/test_o6n_live_software_integration.py，不在本仓库中', allow_module_level=True)
spec = importlib.util.spec_from_file_location('o6n_live_fixture', ROOT/'tests/test_o6n_live_software_integration.py')
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
local_stack = base.local_stack
pytestmark = pytest.mark.skipif(os.environ.get('O6N_RUN_SPEECH_MODELS') != '1',
                               reason='explicit real CPU models required')


def test_real_file_asr_ws_runtime_and_reply_tts(local_stack, monkeypatch):
    import wave
    from apps.web_manager import local_speech
    monkeypatch.setenv('O6N_LOCAL_SPEECH', '1')
    out = ROOT/'.cache/phase-c1'
    sample = ROOT/'.tools/speech/models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/test_wavs/noise2.wav'
    with httpx.Client(trust_env=False, timeout=900) as client:
        try:
            assert client.get(local_stack.base+'/api/local-speech/health').json()['mock'] is False
            response = client.post(local_stack.base+'/api/local-speech/transcriptions', content=sample.read_bytes())
            assert response.status_code == 200, response.text
            transcription = response.json()
            assert transcription['text'] and transcription['mock'] is False
            tag = local_speech.adapter.tts_backend
            transcript_path = out/f'integration-{tag}-transcript.json'
            transcript_path.write_text(json.dumps(transcription,ensure_ascii=False,indent=2))
            result = subprocess.run(['node', str(ROOT/'tests/software-integration/o6n_sdk_roundtrip.mjs'),
                local_stack.ws+'/ws/control', str(transcript_path)], cwd=ROOT, capture_output=True, text=True, timeout=40)
            assert result.returncode == 0, result.stdout+result.stderr
            evidence = json.loads(result.stdout.strip().splitlines()[-1])
            assert evidence['transcript'] == transcription['text']
            assert evidence['executions'] == evidence['restores'] == 1
            text = evidence['summary']
            assert text
            response = client.post(local_stack.base+'/api/local-speech/speech',json={'input':text})
            assert response.status_code == 200, response.text
            assert response.headers['x-speech-mock'] == 'false'
            wav = out/f'integration-{tag}-reply.wav'
            wav.write_bytes(response.content)
            with wave.open(str(wav)) as audio:
                rate, channels, width, frames = audio.getframerate(), audio.getnchannels(), audio.getsampwidth(), audio.getnframes()
                assert rate > 0 and channels == 1 and width == 2 and frames > 0
                pcm = np.frombuffer(audio.readframes(frames),dtype='<i2')
                assert np.max(np.abs(pcm.astype(float))) > 100
            # Compatibility only: real synthesized PCM into the explicit in-memory
            # player fixture, never a claim that a physical speaker was heard.
            async def audio_exchange():
                converted = resample_to_int16(pcm, rate, 16000)
                async with websockets.connect(local_stack.ws+'/ws/audio', origin='http://127.0.0.1') as ws:
                    welcome = json.loads(await ws.recv())
                    assert welcome['sample_rate'] == 16000
                    await ws.send(json.dumps({'type':'tts_meta','request_id':'c1-real-tts',
                        'sample_rate':16000,'channels':1,'sample_format':'s16le'}))
                    assert json.loads(await ws.recv())['status'] == 'accepted'
                    await ws.send(converted.tobytes())
                    ack = json.loads(await ws.recv())
                    assert ack['status'] == 'queued' and ack['chunks'] > 0
                    assert not local_stack.player.audio_queue.empty()
                    return {'input_rate':rate,'wire_rate':16000,'pcm_bytes':converted.nbytes,
                            'ack':ack['status'],'physical_playback':False}
            evidence['audio_ws'] = asyncio.run(audio_exchange())
            health = client.get(local_stack.base+'/api/local-speech/health').json()
            assert health['ready'] is True
            evidence.update(asr=transcription, reply=text, tts_sample_rate=rate, tts_duration=frames/rate,
                physical_audio_verified=False, npu_verified=False, health=health)
            (out/f'integration-{tag}-results.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
        finally:
            # Fixture disables ASGI lifespan; explicitly close only our speech worker.
            if local_speech.adapter.loop and local_speech.adapter.loop.is_running():
                asyncio.run_coroutine_threadsafe(local_speech.adapter.close(), local_speech.adapter.loop).result(10)


def test_real_http_disconnect_timeout_and_recovery(local_stack, monkeypatch):
    from apps.web_manager import local_speech
    monkeypatch.setenv('O6N_LOCAL_SPEECH', '1')
    sample = ROOT/'.tools/speech/models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/test_wavs/noise1-en.wav'
    endpoint = local_stack.base+'/api/local-speech/transcriptions'
    evidence = {}
    try:
        async def disconnect():
            async with httpx.AsyncClient(trust_env=False,timeout=30) as client:
                request = asyncio.create_task(client.post(endpoint,content=sample.read_bytes()))
                deadline = asyncio.get_running_loop().time()+5
                while local_speech.adapter.process is None and asyncio.get_running_loop().time()<deadline:
                    await asyncio.sleep(.01)
                process = local_speech.adapter.process
                assert process is not None
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
                deadline = asyncio.get_running_loop().time()+5
                while process.returncode is None and asyncio.get_running_loop().time()<deadline:
                    await asyncio.sleep(.05)
                assert process.returncode is not None
                assert not local_speech.adapter.health()['ready']
                return {'worker_reaped':True,'returncode':process.returncode}
        evidence['http_disconnect'] = asyncio.run(disconnect())
        monkeypatch.setattr(local_speech.adapter,'timeout',.05)
        with httpx.Client(trust_env=False,timeout=30) as client:
            response = client.post(endpoint,content=sample.read_bytes())
            assert response.status_code == 504,response.text
            assert local_speech.adapter.process is None
            evidence['real_timeout'] = {'http_status':504,'worker_reaped':True}
            monkeypatch.setattr(local_speech.adapter,'timeout',300)
            short = sample.parent/'noise2.wav'
            response = client.post(endpoint,content=short.read_bytes())
            assert response.status_code == 200,response.text
            assert response.json()['mock'] is False and response.json()['text']
            evidence['recovery'] = {'http_status':200,'real_asr':True,
                                    'ready':local_speech.adapter.health()['ready']}
        (ROOT/'.cache/phase-c1/http-failure-results.json').write_text(json.dumps(evidence,indent=2))
    finally:
        if local_speech.adapter.loop and local_speech.adapter.loop.is_running():
            asyncio.run_coroutine_threadsafe(local_speech.adapter.close(), local_speech.adapter.loop).result(10)
