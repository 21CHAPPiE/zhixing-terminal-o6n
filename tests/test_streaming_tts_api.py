import time
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from apps.web_manager import local_speech
from src.local_speech.streaming_tts import SentencePlayer


class SilentSink:
    def write(self, pcm):
        pass
    def finish(self):
        pass
    def abort(self):
        pass


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('O6N_LOCAL_SPEECH', '1')
    monkeypatch.setenv('O6N_STREAMING_TTS', '1')
    monkeypatch.setattr(local_speech.adapter, 'tts_backend', 'melo')
    monkeypatch.setattr(local_speech, '_player', None)
    monkeypatch.setattr(local_speech, 'create_player', lambda *a, **kw:
                        SentencePlayer(lambda text: (b'\x01\x00' * 400, {}), lambda job: SilentSink()))
    app = FastAPI()
    app.include_router(local_speech.router)
    with TestClient(app) as value:
        yield value


def test_real_queue_api_start_status_owner_and_stale_control(client):
    first = client.post('/api/local-speech/playback', json={'input': '第一句。第二句。', 'owner': 'browser', 'sequence': 1})
    assert first.status_code == 200
    request_id = first.json()['request_id']
    assert local_speech._player.ready.wait(1)
    assert local_speech._player.jobs[request_id].done.wait(1)
    status = client.get(f'/api/local-speech/playback/{request_id}?owner=browser')
    assert status.json()['state'] == 'completed'
    assert len(status.json()['chunks']) == 2
    assert client.get(f'/api/local-speech/playback/{request_id}?owner=other').status_code == 404
    assert client.post('/api/local-speech/playback', json={'input': '迟到', 'owner': 'browser', 'sequence': 1}).status_code == 409
    assert client.post('/api/local-speech/playback/cancel', json={'owner': 'browser', 'sequence': 2}).json()['cancelled']
    assert client.post('/api/local-speech/playback/cancel', json={'owner': 'browser', 'sequence': 1}).json()['cancelled'] is False


def test_origin_validation_and_malformed_fields_cannot_open_audio(client):
    valid = {'input': '好的', 'owner': 'browser', 'sequence': 1}
    assert client.post('/api/local-speech/playback', json=valid, headers={'Origin': 'https://other.invalid'}).status_code == 403
    for change in ({'input': ''}, {'input': '长' * 501}, {'owner': ''}, {'sequence': True}, {'sequence': 0}):
        assert client.post('/api/local-speech/playback', json={**valid, **change}).status_code == 422
    assert client.post('/api/local-speech/playback', content=b'not json').status_code == 422


def test_queue_is_opt_in_to_local_melo(monkeypatch, client):
    monkeypatch.setenv('O6N_STREAMING_TTS', '0')
    assert client.post('/api/local-speech/playback', json={'input': '好的', 'owner': 'b', 'sequence': 1}).status_code == 503

