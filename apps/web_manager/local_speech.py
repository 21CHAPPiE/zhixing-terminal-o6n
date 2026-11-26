"""Opt-in same-origin file speech API. No direct action execution."""
import asyncio
import json
from pathlib import Path
import os
import tempfile
import threading
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from src.local_speech.adapter import SpeechAdapter
from src.local_speech.streaming_tts import create_player

router = APIRouter(prefix='/api/local-speech')
adapter = SpeechAdapter(timeout=float(os.environ.get('O6N_SPEECH_TIMEOUT', '300')),
                        tts_backend=os.environ.get('O6N_TTS_BACKEND', 'qwen3'))
MAX_BYTES = 32 * 1024 * 1024
_player = None
_player_lock = threading.Lock()


def board_playback_enabled():
    return enabled() and adapter.tts_backend == 'melo' and os.environ.get('O6N_STREAMING_TTS', '1') == '1'


def playback_player():
    global _player
    if not board_playback_enabled():
        raise HTTPException(503, 'sentence_playback_disabled')
    with _player_lock:
        if _player is None:
            root = Path(__file__).resolve().parents[2]
            directory = root / '.cache/tts-playback'
            directory.mkdir(parents=True, exist_ok=True)
            output = tempfile.mkdtemp(prefix='run-', dir=directory)
            _player = create_player(output, device=os.environ.get('O6N_TTS_DEVICE', 'plughw:C48K2Ch,0'), root=root)
        return _player


@router.on_event('startup')
async def warm_sentence_cache():
    if board_playback_enabled():
        player = playback_player()  # Precompute acknowledgements without playing them.
        await asyncio.to_thread(player.ready.wait, 30)


@router.on_event('shutdown')
async def close_sentence_player():
    global _player
    with _player_lock:
        player, _player = _player, None
    if player is not None:
        await asyncio.to_thread(player.close)


def enabled():
    return os.environ.get('O6N_LOCAL_SPEECH', '0') == '1'


def check_request(request):
    if not enabled():
        raise HTTPException(503, 'local_speech_disabled')
    # Prevent browsers on another origin from spending local CPU or submitting audio.
    origin = request.headers.get('origin')
    if request.headers.get('sec-fetch-site') == 'cross-site' or (
        origin and urlsplit(origin).netloc != request.url.netloc
    ):
        raise HTTPException(403, 'same_origin_required')


@router.get('/health')
async def health():
    return {**adapter.health(), 'enabled': enabled(), 'ready': enabled() and adapter.health()['ready'],
            'board_playback': board_playback_enabled(),
            'sentence_cache_ready': bool(_player and _player.ready.is_set() and not _player.warmup_error)}


async def read_bounded(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, 'audio_too_large')
        body.extend(chunk)
    if not body:
        raise HTTPException(422, 'empty_audio')
    return bytes(body)


async def infer(request, operation, **kwargs):
    inference = asyncio.create_task(adapter.run(operation, **kwargs))
    try:
        while not inference.done():
            if await request.is_disconnected():
                inference.cancel()
                raise HTTPException(499, 'client_disconnected')
            await asyncio.wait({inference}, timeout=0.1)
        return await inference
    except asyncio.TimeoutError:
        raise HTTPException(504, 'speech_timeout')
    except ValueError:
        raise HTTPException(422, 'invalid_audio_or_text')
    except RuntimeError:
        raise HTTPException(503, 'speech_unavailable_or_busy')
    finally:
        if not inference.done():
            inference.cancel()
            await asyncio.gather(inference, return_exceptions=True)


@router.post('/transcriptions')
async def transcriptions(request: Request):
    check_request(request)
    data = await read_bounded(request)
    with tempfile.TemporaryDirectory(prefix='o6n-asr-') as directory:
        audio = Path(directory)/'input.wav'
        audio.write_bytes(data)
        result = await infer(request, 'asr', input=str(audio))
    # The caller sends text through its existing SmartOrb/Assistant callback once.
    return result


@router.post('/speech')
async def speech(request: Request):
    check_request(request)
    body = await read_bounded(request)
    import json
    try:
        text = json.loads(body)['input']
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, 'invalid_text')
    with tempfile.TemporaryDirectory(prefix='o6n-tts-') as directory:
        wav = Path(directory)/'reply.wav'
        result = await infer(request, 'tts', text=text, output=str(wav))
        return Response(wav.read_bytes(), media_type='audio/wav',
                        headers={'X-Speech-Backend': result['backend'], 'X-Speech-Mock': 'false'})


async def playback_request(request):
    check_request(request)
    try:
        body = json.loads(await read_bounded(request))
        owner, sequence = body['owner'], body['sequence']
        if (not isinstance(owner, str) or not 0 < len(owner) <= 80
                or not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 1):
            raise ValueError()
        return body, owner, sequence
    except (ValueError, TypeError, KeyError):
        raise HTTPException(422, 'invalid_playback_request')


@router.post('/playback')
async def start_playback(request: Request):
    body, owner, sequence = await playback_request(request)
    text = body.get('input')
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 500:
        raise HTTPException(422, 'invalid_text')
    try:
        job = await asyncio.to_thread(playback_player().submit, text, owner, sequence)
        return job.snapshot()
    except ValueError:
        raise HTTPException(409, 'stale_speech_generation')


@router.post('/playback/cancel')
async def cancel_playback(request: Request):
    _, owner, sequence = await playback_request(request)
    cancelled = await asyncio.to_thread(playback_player().cancel, owner, sequence)
    return {'cancelled': cancelled}


@router.get('/playback-state')
async def playback_state():
    """Whether the board speaker is emitting speech right now (no text, no owner).

    Lets every page (e.g. the digital human on a display-only screen) follow the real
    board playback; 'playing' is set only while PCM is being written."""
    player = _player if board_playback_enabled() else None
    if player is None:
        return {'speaking': False, 'state': 'idle'}
    with player.condition:
        job = player.current
        state = job.state if job is not None else 'idle'
    return {'speaking': state == 'playing', 'state': state}


@router.get('/playback/{request_id}')
async def playback_status(request_id: str, owner: str, request: Request):
    check_request(request)
    player = playback_player()
    with player.condition:
        job = player.jobs.get(request_id)
        if job is None or job.owner != owner:
            raise HTTPException(404, 'playback_not_found')
        return job.snapshot()
