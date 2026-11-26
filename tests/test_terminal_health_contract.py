"""Protocol health regressions; stdlib only, no server/network/device access."""
import asyncio
import json
from pathlib import Path
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apps.web_manager.terminal_health import collect_terminal_health, probe_channel, proxy_upstream_url


def runtime(**changes):
    result = {'enabled': True, 'started': True, 'protocol_adapter': True, 'mock': False,
              'modules': {name: True for name in ('fusion_engine', 'task_manager',
              'confirmation_manager', 'undo_manager', 'security_manager', 'action_catalog', 'execution_gate')}}
    result.update(changes)
    return result


class FakeSocket:
    def __init__(self, url, state):
        self.url, self.state, self.sent = url, state, None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def send(self, message):
        self.sent = json.loads(message)
        assert self.sent['clientId'] == parse_qs(urlsplit(self.url).query)['clientId'][0]

    async def recv(self):
        if self.state.get('timeout'):
            await asyncio.sleep(1)
        if self.sent:
            return json.dumps({'type': self.state.get('reply', 'heartbeat.ack'),
                               'correlationId': self.sent['requestId']})
        if 'audio' in self.url:
            return json.dumps({'type': self.state.get('audio_type', 'audio_connected'),
                               'protocol_version': '2.0', 'channels': 1,
                               'sample_format': 's16le', 'sample_rate': 16000})
        return json.dumps({'type': 'connected', 'protocol_version': '2.0',
                           'sessionId': 'test-session', 'runtime': self.state.get('runtime', runtime())})


class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, **state):
        return await collect_terminal_health('ws://test/control?token=private', 'ws://test/audio',
            lambda url, **kwargs: FakeSocket(url, state), timeout=0.05)

    async def test_protocol_ready_is_explicitly_not_hardware_or_action_verified(self):
        result = await self.collect()
        self.assertTrue(result['core_ready'])
        self.assertTrue(result['runtime_ready'])
        self.assertFalse(result['hardware_verified'])
        self.assertFalse(result['interaction_verified'])

    async def test_disabled_unstarted_mock_or_incomplete_runtime_never_ready(self):
        for change in ({'enabled': False}, {'started': False}, {'mock': True},
                       {'protocol_adapter': False}, {'modules': {}}):
            with self.subTest(change=change):
                result = await self.collect(runtime=runtime(**change))
                self.assertFalse(result['core_ready'])
                self.assertEqual(result['status'], 'offline')

    async def test_missing_audio_is_degraded_never_full_ready(self):
        result = await self.collect(audio_type='wrong')
        self.assertTrue(result['control_ws'])
        self.assertFalse(result['core_ready'])
        self.assertEqual(result['status'], 'degraded')

    async def test_runtime_must_ack_probe(self):
        result = await self.collect(reply='task.error')
        self.assertFalse(result['runtime_ready'])

    async def test_timeout_is_bounded(self):
        result = await self.collect(timeout=True)
        self.assertFalse(result['core_ready'])
        self.assertIn('TimeoutError', result['checks']['control']['reason'])

    async def test_probe_errors_do_not_leak_tokens(self):
        def broken(*args, **kwargs):
            raise RuntimeError('private-token-in-error')
        result = await probe_channel('ws://private?token=secret', 'control', broken)
        self.assertEqual(result, {'ok': False, 'reason': 'probe_failed:RuntimeError'})

    def test_proxy_preserves_identity_and_server_token_only(self):
        url = proxy_upstream_url('ws://backend:8770?token=server-secret',
            {'clientId': 'terminal', 'clientRole': 'local_terminal', 'token': 'browser-secret', 'host': 'evil'})
        parts = urlsplit(url)
        self.assertEqual(parts.netloc, 'backend:8770')
        self.assertEqual(parse_qs(parts.query), {'clientId': ['terminal'],
            'clientRole': ['local_terminal'], 'token': ['server-secret']})


if __name__ == '__main__':
    unittest.main()
