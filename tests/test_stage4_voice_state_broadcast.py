"""Stage 4: the backend relays the voice-owner terminal's voice state to every client.

Display only: the message never reaches the Runtime and cannot start or stop audio.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.cloud_relay.local_ws_server import LocalWSServer, VOICE_STATE_TOPIC  # noqa: E402


class Socket:
    def __init__(self, messages=(), client_id="terminal"):
        self.path = f"/?clientId={client_id}"
        self.request_headers = {}
        self.remote_address = ("127.0.0.1", 50000)
        self._messages = [json.dumps(m) if isinstance(m, dict) else m for m in messages]
        self.sent = []

    async def send(self, message):
        self.sent.append(json.loads(message))

    async def close(self, code=1000, reason=""):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        await asyncio.sleep(0)
        return self._messages.pop(0)


def _voice_frames(socket):
    return [m["payload"]["state"] for m in socket.sent
            if m.get("type") == "data" and m.get("topic") == VOICE_STATE_TOPIC]


def _server():
    server = LocalWSServer(auth_token="")
    server._runtime = None          # the relay works without the Runtime
    server._protocol_adapter = None
    return server


def test_voice_state_is_broadcast_to_all_clients_and_ends_idle_when_the_reporter_leaves():
    server = _server()
    dashboard = Socket(client_id="business-dashboard")
    server._clients.add(dashboard)
    terminal = Socket([{"type": "voice_state", "state": "listening", "at": 1},
                       {"type": "voice_state", "state": "confirming", "at": 2}])
    asyncio.run(server._handler(terminal))
    assert _voice_frames(dashboard) == ["listening", "confirming", "idle"]
    assert server.voice_state["state"] == "idle"


def test_invalid_voice_states_are_ignored():
    server = _server()
    dashboard = Socket(client_id="business-dashboard")
    server._clients.add(dashboard)
    terminal = Socket([{"type": "voice_state", "state": "rm -rf"},
                       {"type": "voice_state", "state": {"x": 1}},
                       {"type": "voice_state"}])
    asyncio.run(server._handler(terminal))
    assert _voice_frames(dashboard) == []


def test_a_dashboard_that_connects_later_gets_the_current_state():
    server = _server()
    server._voice_state = {"state": "thinking", "updatedAt": 1.0}
    dashboard = Socket(client_id="business-dashboard")
    asyncio.run(server._handler(dashboard))
    assert _voice_frames(dashboard) == ["thinking"]


def test_voice_state_never_reaches_the_runtime():
    class Runtime:
        enabled = True
        calls = []

        def __init__(self):
            self.client_registry = type("R", (), {"register": lambda *a: None})()

        def get_status(self):
            return {}

        def on_client_disconnect(self, *_):
            pass

        async def handle_new_protocol_message_async(self, msg, client_id=""):
            self.calls.append(msg)

    server = LocalWSServer(auth_token="")
    server._runtime = Runtime()
    asyncio.run(server._handler(Socket([{"type": "voice_state", "state": "speaking"}])))
    assert Runtime.calls == []
