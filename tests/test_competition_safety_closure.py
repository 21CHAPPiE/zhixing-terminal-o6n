from __future__ import annotations

import json
import logging
import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter
from src.assistant_runtime.legacy_protocol_adapter import LegacyProtocolAdapter
from src.assistant_runtime.protocol import ActionDescriptor, RiskLevel, TaskState
from src.assistant_runtime.runtime_container import RuntimeContainer
from src.assistant_runtime.security import SecurityManager
from src.assistant_runtime.undo import UndoManager
from apps.cloud_relay.local_ws_server import LocalWSServer


class Resolver:
    def __call__(self, _text, _context):
        return {
            "intent": "flood_risk_analysis",
            "actionName": "flood.runAnalysis",
            "arguments": {},
            "confidence": 0.99,
        }


class FakeWebSocket:
    def __init__(self, path="/", origin=""):
        self.path = path
        self.request_headers = {"Origin": origin} if origin else {}


def _runtime(timeout_s: float = 30) -> RuntimeContainer:
    runtime = RuntimeContainer(
        enabled=True,
        fusion_window_ms=1500,
        confirmation_timeout_s=timeout_s,
        intent_resolver=IntentResolverAdapter(resolver=Resolver()),
    )
    catalog = json.loads((ROOT / "schemas/actions/catalog.json").read_text("utf-8"))
    common = json.loads((ROOT / "schemas/actions/common.schema.json").read_text("utf-8"))
    descriptors = []
    for action in catalog["actions"]:
        definition = action["inputSchema"]["$ref"].rsplit("/", 1)[-1]
        descriptors.append(ActionDescriptor(
            name=action["name"],
            description=action["description"],
            inputSchema={**common["$defs"][definition], "$defs": common["$defs"]},
            riskLevel=action["riskLevel"],
        ))
    runtime.action_catalog.register_actions("business", descriptors)
    runtime.start()
    return runtime


def _pointer(runtime: RuntimeContainer, object_id: str, display_name: str):
    runtime.handle_new_protocol_message({
        "type": "pointer.update",
        "sessionId": "session-a",
        "payload": {
            "objectId": object_id,
            "objectType": "reservoir",
            "displayName": display_name,
            "screenX": 320,
            "screenY": 240,
            "confidence": 0.95,
            "timestamp": int(time.time() * 1000),
        },
    }, "business")


def _speech(runtime: RuntimeContainer, request_id: str):
    return runtime.handle_new_protocol_message({
        "type": "speech.transcript",
        "requestId": request_id,
        "sessionId": "session-a",
        "payload": {
            "text": "分析这里未来6小时的淹没风险",
            "isFinal": True,
            "language": "zh",
        },
    }, "business")


def test_write_cannot_cross_execution_boundary_without_confirmation():
    runtime = _runtime()
    descriptor = runtime.action_catalog.get_action("business", "flood.runAnalysis")
    arguments = {
        "target": {"objectId": "r-1", "objectType": "reservoir", "displayName": "R1"},
        "horizonHours": 6,
        "confirmationId": "confirm-12345678",
        "analysisRequestId": "analysis-12345678",
    }
    valid, errors = runtime.action_catalog.validate_arguments(
        "business", descriptor.name, arguments
    )
    assert valid, errors
    result = runtime.request_action_invoke(
        "task-direct", "request-direct", descriptor.name, arguments, "business"
    )
    assert result["allowed"] is False
    assert result["reason"] == "CONFIRMATION_REQUIRED"


def test_frozen_five_actions_have_competition_risk_levels():
    runtime = _runtime()
    risks = {
        action.name: action.riskLevel.value
        for action in runtime.action_catalog.get_all_actions("business")
    }
    assert risks == {
        "cesium.selectObject": "read",
        "ui.openPanel": "read",
        "flood.runAnalysis": "write",
        "flood.showRange": "read",
        "ui.clearAnalysis": "read",
    }
    assert runtime.request_action_invoke(
        "read-task", "read-request", "ui.openPanel",
        {"panelId": "flood-analysis"}, "business",
    ) == {"allowed": True}


def test_critical_action_is_disabled_by_default():
    runtime = _runtime()
    runtime.action_catalog.register_actions("critical-client", [ActionDescriptor(
        name="warning.publish",
        description="must stay disabled in competition",
        inputSchema={"type": "object", "additionalProperties": False},
        riskLevel="critical",
    )])
    result = runtime.request_action_invoke(
        "critical-task", "critical-request", "warning.publish", {}, "critical-client"
    )
    assert result == {
        "allowed": False,
        "reason": "ACTION_FORBIDDEN",
        "error_code": "ACTION_FORBIDDEN",
    }


def test_confirmation_payload_is_complete_and_expired_confirmation_never_executes():
    runtime = _runtime(timeout_s=0.01)
    _pointer(runtime, "old-reservoir", "旧水库")
    confirmation = _speech(runtime, "speech-expiry")
    assert confirmation["type"] == "confirmation.request"
    assert set(confirmation["payload"]) == {
        "taskId", "conversationId", "rootTaskId", "parentTaskId", "revision",
        "actionName", "humanReadableSummary", "arguments", "riskLevel", "expiresAt",
    }
    task_id = confirmation["payload"]["taskId"]
    time.sleep(0.02)
    response = runtime.handle_new_protocol_message({
        "type": "confirmation.response",
        "requestId": "late-confirmation",
        "payload": {"taskId": task_id, "accepted": True},
    }, "business")
    assert response["payload"]["errorCode"] == "CONFIRMATION_EXPIRED"
    assert runtime.task_manager.get_task(task_id).current_state == TaskState.ERROR
    assert not runtime.execution_gate.has_action_invoke(task_id, "flood.runAnalysis")


def test_confirmed_action_and_arguments_cannot_be_substituted():
    runtime = _runtime()
    _pointer(runtime, "reservoir-1", "水库1")
    confirmation = _speech(runtime, "speech-tamper")
    task_id = confirmation["payload"]["taskId"]
    runtime.task_manager.get_task(task_id).arguments["horizonHours"] = 5
    response = runtime.handle_new_protocol_message({
        "type": "confirmation.response",
        "requestId": "tampered-confirmation",
        "payload": {"taskId": task_id, "accepted": True},
    }, "business")
    assert response["payload"]["errorCode"] == "CONFIRMATION_EXPIRED"
    assert not runtime.execution_gate.has_action_invoke(task_id, "flood.runAnalysis")


def test_correction_discards_old_target_and_requires_fresh_confirmation():
    runtime = _runtime()
    _pointer(runtime, "wrong-reservoir", "错误水库")
    first = _speech(runtime, "speech-old")
    task_id = first["payload"]["taskId"]

    correction = runtime.handle_new_protocol_message({
        "type": "task.correct",
        "requestId": "correct-1",
        "sessionId": "session-a",
        "payload": {"taskId": task_id, "reason": "不是这里"},
    }, "business")
    task = runtime.task_manager.get_task(task_id)
    assert correction["payload"]["errorCode"] == "FUSION_NO_TARGET"
    assert runtime.context_store.get_pointer("business", "session-a") is None
    assert task.current_state == TaskState.UNDERSTANDING
    assert task.resolved_target is None
    assert task.arguments == {}

    _pointer(runtime, "correct-reservoir", "正确水库")
    second = _speech(runtime, "speech-new")
    assert second["type"] == "confirmation.request"
    assert second["payload"]["taskId"] == task_id
    assert second["payload"]["arguments"]["target"]["objectId"] == "correct-reservoir"
    assert "wrong-reservoir" not in json.dumps(second, ensure_ascii=False)


def test_request_replay_unregistered_action_and_schema_are_rejected():
    adapter = LegacyProtocolAdapter()
    message = {
        "version": "1.0.0", "type": "heartbeat", "requestId": "same-request",
        "sessionId": "s", "clientId": "c", "seq": 1,
        "timestamp": int(time.time() * 1000), "payload": {},
    }
    assert adapter.adapt(message)["is_replay"] is False
    assert adapter.adapt(message)["is_replay"] is True

    runtime = _runtime()
    missing = runtime.request_action_invoke("t", "r", "unknown.action", {}, "business")
    assert missing["reason"] == "ACTION_NOT_FOUND"
    invalid = runtime.request_action_invoke(
        "t", "r2", "ui.openPanel", {"panelId": "not-flood-panel"}, "business"
    )
    assert invalid["reason"] == "SCHEMA_INVALID"


def test_only_latest_reversible_action_can_be_undone():
    manager = UndoManager()
    assert manager.register_undo(
        "business", "task-1", "flood.showRange", RiskLevel.READ, "undo-first"
    )
    assert manager.register_undo(
        "business", "task-2", "ui.clearAnalysis", RiskLevel.READ, "undo-latest"
    )
    latest = manager.consume_undo("business")
    assert latest.task_id == "task-2"
    assert latest.undo_token == "undo-latest"
    assert manager.consume_undo("business") is None
    assert not manager.register_undo(
        "business", "task-3", "warning.publish", RiskLevel.CRITICAL, "fake-undo"
    )


def test_origin_token_timestamp_client_and_sequence_checks(caplog):
    strict_server = LocalWSServer(
        auth_token="", allowed_origins=set(), security_strict=True,
        runtime_container=_runtime(),
    )
    assert strict_server._authorize(FakeWebSocket()) == (
        False, "security_not_configured"
    )

    server = LocalWSServer(
        auth_token="super-secret-token-value",
        allowed_origins={"https://dashboard.example"},
        security_strict=True,
        runtime_container=_runtime(),
    )
    assert server._authorize(FakeWebSocket(
        "/?token=super-secret-token-value", "https://dashboard.example"
    )) == (True, "")
    assert server._authorize(FakeWebSocket(
        "/?token=wrong-token", "https://dashboard.example"
    )) == (False, "invalid_token")
    assert server._authorize(FakeWebSocket(
        "/?token=super-secret-token-value", "https://evil.example"
    )) == (False, "origin_not_allowed")

    message = {
        "clientId": "business", "requestId": "request-1", "seq": 1,
        "timestamp": int(time.time() * 1000),
    }
    assert server._validate_new_message(message, "business", -1) == (True, "", 1)
    assert server._validate_new_message(message, "other", -1)[1] == "AUTH_FAILED"
    assert server._validate_new_message(message, "business", 1)[1] == "SEQ_DUPLICATE"
    stale = {**message, "seq": 2, "timestamp": int((time.time() - 60) * 1000)}
    assert server._validate_new_message(stale, "business", 1)[1] == "TIMESTAMP_EXPIRED"

    caplog.set_level(logging.WARNING)
    supplied = "super-secret-token-value"
    server._authorize(FakeWebSocket(f"/?token={supplied}x", "https://dashboard.example"))
    logging.getLogger("server.local_ws_server").warning("authorization rejected: invalid_token")
    assert supplied not in caplog.text
    assert supplied not in SecurityManager().sanitize_log(f"token={supplied}")


def test_production_browser_code_has_no_upstream_api_keys_or_dynamic_execution():
    files = [
        ROOT / "packages/web-sdk/src/index.js",
        ROOT / "src/assistant_runtime/runtime_container.py",
        ROOT / ".env.example",
        ROOT / "apps/guxian_vue/.env.example",
    ]
    files.extend((ROOT / "apps/guxian_vue/src").rglob("*.js"))
    files.extend((ROOT / "apps/guxian_vue/src").rglob("*.vue"))
    source = "\n".join(path.read_text("utf-8") for path in files)
    for forbidden in ("eval(", "new Function", "child_process", "shell=True"):
        assert forbidden not in source
    for browser_secret in (
        "VUE_APP_KDXF_API_KEY", "VUE_APP_KDXF_API_SECRET",
        "VUE_APP_TTS_API_KEY", "VUE_APP_DEEPSEEK_API_KEY", "VUE_APP_LLM_API_KEY",
    ):
        # Identifiers in documentation/comments are not credential reads.
        assert f"process.env.{browser_secret}" not in source
        assert f"process.env['{browser_secret}']" not in source
        assert f'process.env["{browser_secret}"]' not in source
    assert "api.deepseek.com" not in source
    assert "api.siliconflow.cn" not in source


@pytest.mark.skipif(not (ROOT / "apps/api_gateway").is_dir(),
                    reason="需要原项目的 API 网关 apps/api_gateway，不在本仓库中")
def test_existing_gateway_issues_authenticated_short_lived_asr_session(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    from apps.api_gateway.routers import asr
    from apps.api_gateway.auth import require_user_key

    upstream = SimpleNamespace(
        api_key="upstream-api-key",
        get_extra=lambda: {
            "app_id": "upstream-app-id",
            "api_key": "upstream-api-key",
            "api_secret": "upstream-api-secret",
        },
    )

    def fake_pick(_db, capability, user_key_id, callback):
        assert capability == "asr"
        assert user_key_id == 7
        return upstream, callback(upstream)

    monkeypatch.setattr(asr, "pick_and_call", fake_pick)
    response = asyncio.run(asr.create_transcription_session(
        user_key=SimpleNamespace(id=7), db=object()
    ))
    payload = json.loads(response.body)
    assert payload["appId"] == "upstream-app-id"
    assert payload["url"].startswith("wss://iat-api.xfyun.cn/v2/iat?")
    assert payload["expiresInSeconds"] == 60
    assert "upstream-api-secret" not in response.body.decode("utf-8")

    route = next(
        route for route in asr.router.routes
        if route.path == "/v1/audio/transcriptions/session"
    )
    assert any(dependency.call is require_user_key for dependency in route.dependant.dependencies)
