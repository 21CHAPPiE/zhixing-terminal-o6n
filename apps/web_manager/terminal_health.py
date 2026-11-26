"""Bounded protocol checks. Port reachability never implies terminal readiness."""
import asyncio
import json
import os
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def proxy_upstream_url(url, browser_query):
    """Forward protocol identity, never browser-supplied upstream/token settings."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key in ('clientId', 'clientRole'):
        value = browser_query.get(key)
        if value:
            query[key] = value
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def runtime_ready(status):
    required = ('fusion_engine', 'task_manager', 'confirmation_manager', 'undo_manager',
                'security_manager', 'action_catalog', 'execution_gate')
    return (isinstance(status, dict) and status.get('enabled') is True
            and status.get('started') is True and status.get('protocol_adapter') is True
            and status.get('mock') is not True
            and all(status.get('modules', {}).get(name) is True for name in required))


async def probe_channel(url, channel, connect, timeout=2.0, origin=None):
    """connect is injectable so regressions need no network or third-party package."""
    async def check():
        request_id = 'health-' + uuid.uuid4().hex
        target = proxy_upstream_url(url, {'clientId': request_id})
        async with connect(target, open_timeout=timeout, close_timeout=0.5, origin=origin) as ws:
            greeting = json.loads(await ws.recv())
            expected = 'connected' if channel == 'control' else 'audio_connected'
            if greeting.get('type') != expected or greeting.get('protocol_version') != '2.0':
                return {'ok': False, 'reason': 'invalid_handshake'}
            if channel == 'audio':
                valid = (greeting.get('sample_format') == 's16le'
                         and greeting.get('channels') == 1
                         and isinstance(greeting.get('sample_rate'), int)
                         and greeting['sample_rate'] > 0)
                return {'ok': valid, 'reason': '' if valid else 'invalid_audio_format'}
            runtime = greeting.get('runtime') or {}
            if not runtime_ready(runtime):
                return {'ok': False, 'reason': 'runtime_not_ready'}
            await ws.send(json.dumps({
                'version': '1.0.0', 'type': 'heartbeat', 'requestId': request_id,
                'clientId': request_id, 'sessionId': greeting.get('sessionId', ''),
                'seq': 1, 'timestamp': int(time.time() * 1000), 'payload': {},
            }))
            for _ in range(8):
                reply = json.loads(await ws.recv())
                if reply.get('type') == 'heartbeat.ack' and reply.get('correlationId') == request_id:
                    return {'ok': True, 'reason': '', 'runtime': runtime}
                if reply.get('type') in ('error', 'task.error'):
                    return {'ok': False, 'reason': 'runtime_rejected_probe'}
            return {'ok': False, 'reason': 'runtime_no_ack'}
    try:
        return await asyncio.wait_for(check(), timeout)
    except Exception as exc:
        # Never return URLs, tokens, upstream exception text or private payloads.
        return {'ok': False, 'reason': 'probe_failed:' + type(exc).__name__}


async def collect_terminal_health(control_url, audio_url, connect, timeout=2.0, origin=None):
    control, audio = await asyncio.gather(
        probe_channel(control_url, 'control', connect, timeout, origin),
        probe_channel(audio_url, 'audio', connect, timeout, origin),
    )
    ready = control['ok'] and audio['ok']
    return {
        'status': 'ready' if ready else ('degraded' if control['ok'] else 'offline'),
        'manager_alive': True,
        'control_ws': control['ok'], 'audio_ws': audio['ok'],
        'runtime_ready': control['ok'], 'core_ready': ready,
        'readiness_scope': 'ws_runtime_protocol',
        'interaction_verified': False,
        'hardware_verified': False,
        'protocol_version': '2.0',
        'checks': {'control': control, 'audio': audio},
    }


def probe_origin():
    explicit = os.environ.get('WEB_TERMINAL_PROBE_ORIGIN')
    if explicit:
        return explicit
    parts = urlsplit(os.environ.get('WEB_TERMINAL_URL', ''))
    if parts.scheme and parts.netloc:
        return parts.scheme + '://' + parts.netloc
    port = os.environ.get('WEB_TERMINAL_PORT', os.environ.get('WEB_PORT', '8080'))
    return 'http://127.0.0.1:' + port


async def wait_for_backend(timeout=30):
    """CLI used by the foreground supervisor; does not start any service."""
    import os
    import websockets
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    def endpoint(name, default):
        parts = urlsplit(os.environ.get(name, default))
        query = dict(parse_qsl(parts.query))
        token = os.environ.get('ROCK5A_WS_TOKEN', '').strip()
        if token:
            query.setdefault('token', token)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        health = await collect_terminal_health(
            endpoint('ROCK5A_CONTROL_WS_URL', 'ws://127.0.0.1:8770'),
            endpoint('ROCK5A_AUDIO_WS_URL', 'ws://127.0.0.1:8771'),
            websockets.connect, origin=probe_origin(),
        )
        if health['core_ready']:
            return
        await asyncio.sleep(0.2)
    raise RuntimeError('WebSocket/Runtime readiness timed out')


if __name__ == '__main__':
    import os
    import sys
    try:
        asyncio.run(wait_for_backend(float(os.environ.get('WEB_STARTUP_TIMEOUT', '30'))))
    except Exception as exc:
        print('[ERROR] Backend readiness failed: ' + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
