import asyncio
import json

from apps.cloud_relay.local_ws_server import LocalWSServer
from src.assistant_runtime.runtime_container import RuntimeContainer


REQUESTER = "business-dashboard"
PROVIDER = "guxian-reservoir-service"
ACTION = "reservoir.getStatus"


def action_descriptor():
    return {
        "name": ACTION,
        "description": "查询水库实时状态",
        "inputSchema": {
            "type": "object",
            "properties": {"reservoirId": {"type": "string"}},
            "required": ["reservoirId"],
        },
        "riskLevel": "read",
    }


class CapturingResolver:
    def __init__(self):
        self.contexts = []

    def __call__(self, _text, context):
        self.contexts.append(context)
        return {
            "intent": "query_reservoir_status",
            "actionName": ACTION,
            "arguments": {"reservoirId": "XF-001"},
            "confidence": 0.99,
        }


class FakeWebSocket:
    def __init__(self):
        self.messages = []

    async def send(self, message):
        self.messages.append(json.loads(message))


def register(runtime, client_id=PROVIDER):
    runtime.handle_new_protocol_message({
        "type": "action.catalog",
        "requestId": f"catalog-{client_id}",
        "payload": {"actions": [action_descriptor()]},
    }, client_id)


def speech(runtime, request_id="speech-1"):
    return runtime.handle_new_protocol_message({
        "type": "speech.transcript",
        "requestId": request_id,
        "sessionId": "browser-session",
        "conversationId": "conversation-1",
        "payload": {
            "text": "薛峰水库水位多少？",
            "isFinal": True,
            "language": "zh",
        },
    }, REQUESTER)


def result(runtime, invoke, *, summary="【薛峰水库】实时水位 912.98 m"):
    return runtime.handle_new_protocol_message({
        "type": "action.result",
        "requestId": "java-result-1",
        "correlationId": invoke["requestId"],
        "payload": {
            "taskId": invoke["payload"]["taskId"],
            "actionName": ACTION,
            "success": True,
            "summary": summary,
            "output": {"reservoirId": "XF-001", "waterLevel": 912.98},
        },
    }, PROVIDER)


def runtime_with_resolver():
    resolver = CapturingResolver()
    return RuntimeContainer(intent_resolver=resolver), resolver


def test_cross_client_action_is_visible_to_requester_intent_resolver():
    runtime, resolver = runtime_with_resolver()
    register(runtime)

    invoke = speech(runtime)

    assert ACTION in resolver.contexts[-1]["allowedActions"]
    assert invoke["type"] == "action.invoke"


def test_action_invoke_is_routed_only_to_the_unique_provider_connection():
    runtime, _ = runtime_with_resolver()
    register(runtime)
    invoke = speech(runtime)
    requester_ws = FakeWebSocket()
    provider_ws = FakeWebSocket()
    server = LocalWSServer(runtime_container=runtime, security_strict=False)
    server._clients_by_id = {REQUESTER: requester_ws, PROVIDER: provider_ws}

    asyncio.run(server._send_runtime_response(invoke, requester_ws, REQUESTER))

    assert requester_ws.messages == []
    assert [message["type"] for message in provider_ws.messages] == ["action.invoke"]
    assert provider_ws.messages[0]["payload"]["actionName"] == ACTION


def test_provider_result_is_completed_and_routed_back_to_requester_with_output():
    runtime, _ = runtime_with_resolver()
    register(runtime)
    invoke = speech(runtime)
    completion = result(runtime, invoke)
    requester_ws = FakeWebSocket()
    provider_ws = FakeWebSocket()
    server = LocalWSServer(runtime_container=runtime, security_strict=False)
    server._clients_by_id = {REQUESTER: requester_ws, PROVIDER: provider_ws}

    asyncio.run(server._send_runtime_response(completion, provider_ws, PROVIDER))

    assert provider_ws.messages == []
    assert requester_ws.messages[0]["type"] == "task.status"
    payload = requester_ws.messages[0]["payload"]
    assert payload["state"] == "COMPLETED"
    assert payload["summary"] == "【薛峰水库】实时水位 912.98 m"
    assert payload["output"]["waterLevel"] == 912.98


def test_action_without_provider_returns_action_not_found():
    runtime, _ = runtime_with_resolver()

    decision = runtime.request_action_invoke(
        "task-1", "invoke-1", ACTION, {"reservoirId": "XF-001"}, PROVIDER
    )

    assert decision["allowed"] is False
    assert decision["error_code"] == "ACTION_NOT_FOUND"


def test_duplicate_action_providers_are_rejected_as_ambiguous():
    runtime, _ = runtime_with_resolver()
    register(runtime, "provider-a")
    register(runtime, "provider-b")

    response = speech(runtime, "speech-ambiguous")

    assert response["type"] == "task.error"
    assert response["payload"]["errorCode"] == "ACTION_PROVIDER_AMBIGUOUS"
    assert "provider-a" in response["payload"]["errorMessage"]
    assert "provider-b" in response["payload"]["errorMessage"]


def test_provider_disconnect_removes_actions_from_global_discovery():
    runtime, _ = runtime_with_resolver()
    register(runtime)
    assert ACTION in runtime.action_catalog.get_global_action_names()

    runtime.on_client_disconnect(PROVIDER, "provider-session")

    assert ACTION not in runtime.action_catalog.get_global_action_names()
    assert runtime.action_catalog.find_action_providers(ACTION) == []
