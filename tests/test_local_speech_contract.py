"""Offline adapters tested without loading model weights or opening devices."""
import asyncio
import json
from pathlib import Path
import sys

import pytest
from src.local_speech import adapter as module


@pytest.fixture
def fake_worker(tmp_path, monkeypatch):
    # Explicit process-level test substitute, never selected by production config.
    worker = tmp_path/'src/local_speech/worker.py'
    worker.parent.mkdir(parents=True)
    worker.write_text('''import json,sys,time
for line in sys.stdin:
 job=json.loads(line)
 if job.get('slow'):time.sleep(30)
 if job.get('fail'):print(json.dumps({'ok':False,'error':'test failure'}),flush=True)
 else:print(json.dumps({'ok':True,'result':{'text':'test only','mock':True}}),flush=True)
''')
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    return module.SpeechAdapter(python=sys.executable, model_root=tmp_path, timeout=.2)


def test_unloaded_models_not_ready(fake_worker):
    assert fake_worker.health()['ready'] is False
    assert fake_worker.health()['configured'] is False


def test_worker_reused_then_reaped(fake_worker):
    async def run():
        try:
            assert (await fake_worker.run('asr'))['mock'] is True
            pid = fake_worker.process.pid
            await fake_worker.run('tts')
            assert fake_worker.health()['loaded'] == []
            assert not fake_worker.health()['ready']
            assert fake_worker.process.pid == pid
        finally:
            process = fake_worker.process
            await fake_worker.close()
        assert process.returncode is not None
        assert not fake_worker.health()['ready']
    asyncio.run(run())


def test_timeout_reaps_worker_and_retry_recovers(fake_worker):
    async def run():
        with pytest.raises(asyncio.TimeoutError):
            await fake_worker.run('asr', slow=True)
        assert fake_worker.process is None
        assert fake_worker.health()['last_error'] == 'TimeoutError'
        try:
            assert (await fake_worker.run('asr'))['mock']
        finally:
            await fake_worker.close()
    asyncio.run(run())


def test_cancel_and_busy_rejection(fake_worker):
    async def run():
        job = asyncio.create_task(fake_worker.run('asr', slow=True))
        await asyncio.sleep(.05)
        process = fake_worker.process
        with pytest.raises(RuntimeError, match='busy'):
            await fake_worker.run('tts')
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert process.returncode is not None
        assert not fake_worker.health()['ready']
    asyncio.run(run())


def test_engine_failure_is_not_success(fake_worker):
    async def run():
        with pytest.raises(ValueError, match='test failure'):
            await fake_worker.run('asr', fail=True)
        assert not fake_worker.health()['ready']
    asyncio.run(run())


def test_api_disabled_and_origin_and_empty(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from apps.web_manager import local_speech
    app = FastAPI()
    app.include_router(local_speech.router)
    with TestClient(app) as client:
        monkeypatch.delenv('O6N_LOCAL_SPEECH', raising=False)
        assert client.post('/api/local-speech/speech', json={'input':'test'}).status_code == 503
        assert client.get('/api/local-speech/health').json()['ready'] is False
        monkeypatch.setenv('O6N_LOCAL_SPEECH','1')
        assert client.post('/api/local-speech/transcriptions', content=b'a',
            headers={'Origin':'http://evil.invalid'}).status_code == 403
        assert client.post('/api/local-speech/transcriptions', content=b'').status_code == 422
        for value in ('', 'x'*501, 123):
            assert client.post('/api/local-speech/speech',json={'input':value}).status_code == 422


def test_backend_selection_is_explicit_and_validated():
    with pytest.raises(ValueError, match='unsupported_tts_backend'):
        module.SpeechAdapter(tts_backend='automatic-mock')
    assert module.SpeechAdapter(tts_backend='melo').health()['tts_backend'] == 'melo'


def test_api_timeout_failure_and_upload_bound(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from apps.web_manager import local_speech
    app = FastAPI()
    app.include_router(local_speech.router)
    monkeypatch.setenv('O6N_LOCAL_SPEECH','1')
    async def timeout(*args, **kwargs):
        raise asyncio.TimeoutError()
    async def failure(*args, **kwargs):
        raise RuntimeError('test unavailable')
    async def invalid(*args, **kwargs):
        raise ValueError('test invalid audio')
    with TestClient(app) as client:
        for method, status in ((timeout,504),(failure,503),(invalid,422)):
            monkeypatch.setattr(local_speech.adapter, 'run', method)
            response = client.post('/api/local-speech/transcriptions', content=b'test fixture')
            assert response.status_code == status
        monkeypatch.setattr(local_speech,'MAX_BYTES',3)
        assert client.post('/api/local-speech/transcriptions',content=b'four').status_code == 413
