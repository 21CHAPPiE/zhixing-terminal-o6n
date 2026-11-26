import asyncio
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "apps" / "cloud_relay"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from local_ws_server import LocalWSServer  # noqa: E402


class FakeWebSocket:
    def __init__(self, messages=(), path="/", origin="", remote_address=("127.0.0.1", 54321)):
        self.path = path
        self.request_headers = {"Origin": origin} if origin else {}
        self.remote_address = remote_address
        self._messages = list(messages)
        self.sent = []
        self.closed = None

    async def send(self, message):
        self.sent.append(message)

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class LocalWSServerTests(unittest.IsolatedAsyncioTestCase):
    def test_authorization_requires_matching_token_and_origin(self):
        server = LocalWSServer(
            auth_token="pair-secret",
            allowed_origins={"http://terminal.local"},
        )

        allowed = FakeWebSocket(
            path="/?token=pair-secret",
            origin="http://terminal.local",
        )
        bad_token = FakeWebSocket(
            path="/?token=wrong",
            origin="http://terminal.local",
        )
        bad_origin = FakeWebSocket(
            path="/?token=pair-secret",
            origin="http://other.local",
        )

        self.assertEqual(server._authorize(allowed), (True, ""))
        self.assertEqual(server._authorize(bad_token), (False, "invalid_token"))
        self.assertEqual(server._authorize(bad_origin), (False, "origin_not_allowed"))

    def test_loopback_proxy_with_no_origin_header_is_exempt_from_allowlist(self):
        # web_manager/server.py's /ws/control and /ws/audio proxies (used by Rock5A's own
        # terminal page) connect via plain websockets.connect() with no `origin=` set, so a
        # legitimate same-machine proxy hop never sends an Origin header. It still needs a
        # valid token when one is configured.
        server = LocalWSServer(
            auth_token="pair-secret",
            allowed_origins={"http://terminal.local"},
        )
        loopback_no_origin = FakeWebSocket(path="/?token=pair-secret", origin="")
        self.assertEqual(server._authorize(loopback_no_origin), (True, ""))

        loopback_wrong_token = FakeWebSocket(path="/?token=wrong", origin="")
        self.assertEqual(server._authorize(loopback_wrong_token), (False, "invalid_token"))

    def test_non_loopback_peer_with_no_origin_header_is_still_rejected(self):
        # The loopback exemption must not become a blanket bypass for any client that simply
        # omits an Origin header — only a peer whose source IP is actually this machine.
        server = LocalWSServer(
            auth_token="pair-secret",
            allowed_origins={"http://terminal.local"},
        )
        remote_no_origin = FakeWebSocket(
            path="/?token=pair-secret", origin="", remote_address=("203.0.113.5", 5555)
        )
        self.assertEqual(server._authorize(remote_no_origin), (False, "origin_not_allowed"))

    async def test_handler_sends_v2_welcome_and_pong(self):
        server = LocalWSServer(auth_token="")
        websocket = FakeWebSocket(messages=[json.dumps({"type": "ping", "id": "p-1"})])

        await server._handler(websocket)

        self.assertEqual(server.stats["connections_total"], 1)
        self.assertEqual(server.client_count, 0)
        welcome, pong = [json.loads(message) for message in websocket.sent]
        self.assertEqual(welcome["type"], "connected")
        self.assertEqual(welcome["protocol_version"], "2.0")
        self.assertTrue(welcome["capabilities"]["gesture"])
        self.assertEqual(pong["type"], "pong")
        self.assertEqual(pong["id"], "p-1")

    async def test_rejected_client_is_closed_with_policy_code(self):
        server = LocalWSServer(auth_token="pair-secret")
        websocket = FakeWebSocket(path="/?token=wrong")

        await server._handler(websocket)

        self.assertEqual(websocket.closed, (1008, "invalid_token"))
        self.assertEqual(server.stats["connections_rejected"], 1)
        self.assertEqual(server.client_count, 0)

    async def test_broadcast_raw_counts_only_successful_delivery(self):
        server = LocalWSServer(auth_token="")
        first = FakeWebSocket()
        second = FakeWebSocket()
        server._clients.update({first, second})

        await server._broadcast_raw('{"type":"data"}')

        self.assertEqual(first.sent, ['{"type":"data"}'])
        self.assertEqual(second.sent, ['{"type":"data"}'])
        self.assertEqual(server.stats["messages_sent"], 2)
        self.assertEqual(server.stats["bytes_sent"], 30)


if __name__ == "__main__":
    unittest.main()
