#!/usr/bin/env python3
"""Import/ASGI checks without hardware, network, model loading or LLM requests."""
import ctypes
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

def guard(event, args):
    if event in ('socket.bind', 'socket.connect'):
        raise RuntimeError('Network access is forbidden in software smoke checks')
    if event == 'open' and args and isinstance(args[0], (str, bytes)):
        name = str(args[0])
        if any(part in name for part in ('/dev/video', '/dev/snd/', '/dev/aipu')):
            raise RuntimeError('Hardware access is forbidden in software smoke checks')

sys.addaudithook(guard)
for name in ('numpy', 'scipy', 'mediapipe', 'cv2', 'sounddevice', 'anthropic', 'websockets'):
    assert importlib.util.find_spec(name), f'Missing dependency: {name}'
ctypes.CDLL(str(ROOT / '.tools/runtime-libs/usr/lib/aarch64-linux-gnu/libportaudio.so.2'))
from src.assistant_runtime.runtime_container import RuntimeContainer
runtime = RuntimeContainer(enabled=True, intent_resolver=lambda text, ctx: None)
assert runtime.handle_new_protocol_message({
    'type': 'speech.transcript', 'requestId': 'smoke-partial',
    'payload': {'text': '界面测试', 'isFinal': False}}, 'smoke') is None
assert runtime.intent_resolver.call_count == 0
from fastapi.testclient import TestClient
from apps.web_manager.server import app
with TestClient(app) as client:
    page = client.get('/guxian/')
    assert page.status_code == 200 and '<html' in page.text.lower()
    info = client.get('/guxian/build-info.json').json()
    assert info['buildTarget'] == 'rock5a-local-terminal'
    assert client.get('/api/local-speech/health').status_code == 200
print(json.dumps({'software_smoke': 'PASS', 'asgi_static_page': 'PASS',
    'partial_cannot_execute': 'PASS', 'hardware_model_inference': 'NOT_RUN',
    'service_start': 'NOT_RUN', 'llm_live_call': 'NOT_RUN'}, ensure_ascii=False))
