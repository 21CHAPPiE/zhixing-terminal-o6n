from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter
from src.assistant_runtime.protocol import ActionDescriptor
from src.assistant_runtime.runtime_container import RuntimeContainer


class ResolverSpy:
    def __init__(self):
        self.calls = []

    def __call__(self, text, context):
        self.calls.append((text, context))
        return {
            "intent": "flood_risk_analysis",
            "actionName": "flood.runAnalysis",
            "arguments": {},
            "confidence": 0.95,
        }


def _schema_for(action, catalog, common):
    ref = action["inputSchema"]["$ref"]
    name = ref.rsplit("/", 1)[-1]
    return {**common["$defs"][name], "$defs": common["$defs"]}


def runtime(window_ms=1500):
    spy = ResolverSpy()
    container = RuntimeContainer(
        enabled=True,
        fusion_window_ms=window_ms,
        intent_resolver=IntentResolverAdapter(resolver=spy),
    )
    container.start()
    catalog = json.loads((ROOT / "schemas/actions/catalog.json").read_text(encoding="utf-8"))
    common = json.loads((ROOT / "schemas/actions/common.schema.json").read_text(encoding="utf-8"))
    descriptors = [
        ActionDescriptor(
            name=action["name"],
            description=action["description"],
            inputSchema=_schema_for(action, catalog, common),
            riskLevel=action["riskLevel"],
        )
        for action in catalog["actions"]
    ]
    container.action_catalog.register_actions("business", descriptors)
    return container, spy


def pointer(container, *, session="session-a", timestamp=None, candidates=None):
    payload = {
        "objectId": "reservoir-real-42",
        "objectType": "reservoir",
        "displayName": "真实命中水库",
        "confidence": 0.93,
        "screenX": 510,
        "screenY": 320,
        "timestamp": timestamp or int(time.time() * 1000),
    }
    if candidates is not None:
        payload["candidates"] = candidates
    container.handle_new_protocol_message({
        "type": "pointer.update", "sessionId": session, "payload": payload,
    }, "business")


def speech(container, text="分析这里未来6小时的淹没风险", request="speech-1", session="session-a", final=True):
    return container.handle_new_protocol_message({
        "type": "speech.transcript",
        "requestId": request,
        "sessionId": session,
        "payload": {"text": text, "isFinal": final, "language": "zh"},
    }, "business")


def start_confirmed_task(container):
    pointer(container)
    confirmation = speech(container)
    assert confirmation["type"] == "confirmation.request"
    task_id = confirmation["payload"]["taskId"]
    invoke = container.handle_new_protocol_message({
        "type": "confirmation.response",
        "requestId": "confirm-response-1",
        "payload": {"taskId": task_id, "accepted": True},
    }, "business")
    return task_id, invoke


def real_analysis_artifact():
    return {
        "analysisId": "real-analysis-from-api",
        "target": {
            "objectId": "reservoir-real-42",
            "objectType": "reservoir",
            "displayName": "真实命中水库",
        },
        "horizonHours": 6,
        "source": {
            "kind": "fastapi",
            "service": "existing-flood-service",
            "endpoint": "/hydro/flood-analysis",
            "requestId": "real-request-1",
        },
        "range": {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "id": "range-1",
                "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [0, 0]]]},
                "properties": {"timestepHours": 6, "riskLevel": "high"},
            }],
        },
        "metrics": {
            "riskLevel": "high",
            "maxInundationAreaKm2": 1.2,
            "generatedAt": "2026-07-27T00:00:00Z",
        },
    }


def test_final_transcript_enters_context_and_fusion_engine():
    container, spy = runtime()
    pointer(container)
    response = speech(container)
    stored = container.context_store.get_speech("business", "session-a")
    assert stored and stored.is_final and "未来6小时" in stored.text
    assert response["type"] == "confirmation.request"
    assert len(spy.calls) == 1


def test_interim_is_display_only_and_creates_no_task():
    container, spy = runtime()
    assert speech(container, text="分析这", final=False) is None
    assert container.context_store.get_speech("business", "session-a") is None
    assert container.task_manager.get_current_task("business", "session-a") is None
    assert spy.calls == []


def test_deictic_here_binds_real_pointer_target():
    container, spy = runtime()
    pointer(container)
    response = speech(container)
    task = container.task_manager.get_task(response["payload"]["taskId"])
    assert task.arguments["target"]["objectId"] == "reservoir-real-42"
    assert spy.calls[0][1]["resolvedTarget"]["displayName"] == "真实命中水库"


def test_expired_pointer_is_not_bound():
    container, spy = runtime(window_ms=5)
    pointer(container)
    time.sleep(0.02)
    response = speech(container)
    assert response["payload"]["errorCode"] == "FUSION_WINDOW_EXPIRED"
    assert container.task_manager.get_current_task("business", "session-a") is None
    assert spy.calls == []


def test_missing_pointer_requests_reselection_without_guessing():
    container, spy = runtime()
    response = speech(container)
    assert response["payload"]["errorCode"] == "FUSION_NO_TARGET"
    assert "重新选择" in response["payload"]["errorMessage"]
    assert spy.calls == []


def test_control_commands_never_enter_intent_resolver():
    container, spy = runtime()
    for index, command in enumerate(("取消", "停一下", "不是这里", "重新选择", "撤销上一步", "继续")):
        speech(container, text=command, request=f"control-{index}")
    assert spy.calls == []


def test_continue_accepts_pending_confirmation_without_llm():
    container, spy = runtime()
    pointer(container)
    confirmation = speech(container)
    task_id = confirmation["payload"]["taskId"]
    invoke = speech(container, text="继续", request="control-continue")
    assert invoke["type"] == "action.invoke"
    assert invoke["payload"]["taskId"] == task_id
    assert len(spy.calls) == 1


def test_duplicate_final_creates_only_one_task():
    container, _ = runtime()
    pointer(container)
    first = speech(container, request="speech-1")
    second = speech(container, request="speech-2")
    assert first["payload"]["taskId"] == second["payload"]["taskId"]
    assert len(container.task_manager._tasks) == 1


def test_different_final_cannot_create_a_second_active_task():
    container, _ = runtime()
    pointer(container)
    first = speech(container, request="speech-1")
    second = speech(container, text="请分析这里的风险", request="speech-2")
    assert second["payload"]["errorCode"] == "TASK_STATE_INVALID"
    assert second["payload"]["taskId"] == first["payload"]["taskId"]
    assert len(container.task_manager._tasks) == 1


def test_action_invoke_is_sent_once_for_same_task_action():
    container, _ = runtime()
    task_id, invoke = start_confirmed_task(container)
    assert invoke["type"] == "action.invoke"
    assert invoke["payload"]["actionName"] == "flood.runAnalysis"
    duplicate = container.request_action_invoke(
        task_id, "invoke-another", "flood.runAnalysis",
        invoke["payload"]["arguments"], "business",
    )
    assert duplicate == {"allowed": False, "reason": "duplicate_invoke"}


def test_duplicate_action_result_is_ignored_and_show_range_sent_once():
    container, _ = runtime()
    task_id, invoke = start_confirmed_task(container)
    result = {
        "type": "action.result",
        "requestId": "result-run-1",
        "correlationId": invoke["requestId"],
        "payload": {
            "taskId": task_id,
            "actionName": "flood.runAnalysis",
            "success": True,
            "output": {"analysis": real_analysis_artifact()},
        },
    }
    next_invoke = container.handle_new_protocol_message(result, "business")
    assert next_invoke["payload"]["actionName"] == "flood.showRange"
    assert container.handle_new_protocol_message({
        **result, "requestId": "result-run-duplicate",
    }, "business") is None


def test_completed_task_cannot_be_replayed_after_reconnect():
    container, _ = runtime()
    task_id, _ = start_confirmed_task(container)
    task = container.task_manager.get_task(task_id)
    container.execution_gate.mark_completed(task_id)
    container.on_client_disconnect("business", "session-a")
    replay = container.request_action_invoke(
        task_id, "invoke-after-reconnect", task.selected_action, task.arguments, "business"
    )
    assert replay == {"allowed": False, "reason": "duplicate_invoke"}


def test_runtime_gate_prevents_legacy_and_taskmanager_double_execution():
    smart_orb = (ROOT / "apps/guxian_vue/src/components/SmartOrb.vue").read_text(encoding="utf-8")
    app = (ROOT / "apps/guxian_vue/src/App.vue").read_text(encoding="utf-8")
    assert "if (isCompetitionRuntimeEnabled())" in smart_orb
    production_branch = smart_orb.split("if (isCompetitionRuntimeEnabled())", 1)[1].split(
        "// Rollback mode", 1
    )[0]
    assert "this.$emit('speech-transcript', text, 'zh')" in production_branch
    assert '@speech-transcript="sendAssistantTranscript"' in app
    assert "this.assistant.reportSpeechTranscript(text, true, language, metadata)" in app
    assert "requestId: transcriptMetadata?.requestId" in app
    assert "this._processInput(text)" not in production_branch
    assert "this._processInput(text)" in smart_orb.split("// Rollback mode", 1)[1]


def test_multiple_pointer_candidates_require_explicit_confirmation():
    container, _ = runtime()
    pointer(container, candidates=[
        {"objectId": "reservoir-real-42", "objectType": "reservoir", "displayName": "真实命中水库"},
        {"objectId": "region-real-7", "objectType": "region", "displayName": "候选区域"},
    ])
    response = speech(container)
    assert response["type"] == "confirmation.request"
    assert "多个候选" in response["payload"]["humanReadableSummary"]
