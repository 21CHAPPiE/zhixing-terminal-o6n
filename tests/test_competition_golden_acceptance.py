from __future__ import annotations

import json
import sys
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter
from src.assistant_runtime.protocol import ActionDescriptor, TaskState
from src.assistant_runtime.runtime_container import RuntimeContainer
from gesture_ws_payload import build_gesture_ws_payload


CLIENT_ID = "business-dashboard-acceptance"
SESSION_ID = "competition-session"
CONVERSATION_ID = "conversation-golden-acceptance"
GOLDEN_TEXT = "分析这里未来6小时的淹没风险"


class FloodIntentResolver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, text: str, context: dict) -> dict:
        self.calls.append((text, context))
        return {
            "intent": "flood_risk_analysis",
            "actionName": "flood.runAnalysis",
            "arguments": {},
            "confidence": 0.99,
        }


class CesiumAcceptanceAdapter:
    """A deterministic pick/render adapter; it never invents an analysis result."""

    def __init__(self) -> None:
        self.pick_target = {
            "objectId": "reservoir-picked-101",
            "objectType": "reservoir",
            "displayName": "验收水库101",
        }
        self.layers: list[str] = []
        self.snapshots: dict[str, list[str]] = {}
        self.invocations: list[tuple[str, str, str]] = []

    def pick(self, screen_x: float, screen_y: float) -> dict | None:
        if 0.0 <= screen_x <= 1.0 and 0.0 <= screen_y <= 1.0:
            return deepcopy(self.pick_target)
        return None

    def execute(self, task_id: str, action_name: str, arguments: dict) -> dict:
        target_id = (
            arguments.get("target", {}).get("objectId")
            or arguments.get("analysis", {}).get("target", {}).get("objectId")
        )
        self.invocations.append((task_id, action_name, target_id))
        if action_name == "flood.runAnalysis":
            return {"analysis": analysis_fixture(arguments["target"])}
        if action_name == "flood.showRange":
            token = f"undo:{task_id}:flood.showRange"
            self.snapshots[token] = list(self.layers)
            self.layers.append(arguments["analysis"]["analysisId"])
            return {
                "analysisId": arguments["analysis"]["analysisId"],
                "undoToken": token,
            }
        raise AssertionError(f"unexpected action: {action_name}")

    def undo(self, token: str) -> None:
        self.layers = self.snapshots.pop(token)


def analysis_fixture(target: dict) -> dict:
    """Schema-valid API response fixture for the acceptance boundary."""
    return {
        "analysisId": f"analysis-{target['objectId']}",
        "target": deepcopy(target),
        "horizonHours": 6,
        "source": {
            "kind": "fastapi",
            "service": "acceptance-existing-flood-service-adapter",
            "endpoint": "/hydro/flood-analysis",
            "requestId": f"api-{target['objectId']}",
        },
        "range": {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "id": f"range-{target['objectId']}",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[110.0, 34.0], [110.1, 34.0], [110.0, 34.0]]],
                },
                "properties": {"timestepHours": 6, "riskLevel": "high"},
            }],
        },
        "metrics": {
            "riskLevel": "high",
            "maxInundationAreaKm2": 1.25,
            "generatedAt": "2026-07-27T00:00:00Z",
        },
    }


def runtime() -> tuple[RuntimeContainer, FloodIntentResolver]:
    resolver = FloodIntentResolver()
    container = RuntimeContainer(
        enabled=True,
        fusion_window_ms=1500,
        intent_resolver=IntentResolverAdapter(resolver=resolver),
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
    container.action_catalog.register_actions(CLIENT_ID, descriptors)
    container.start()
    return container, resolver


def gesture_frame(now_ms: int) -> dict:
    raw = {
        "primary_hand": "right",
        "right": {
            "is_active": True,
            "gesture": "Pointing_Up",
            "confidence": 0.96,
            "stable_track_id": 37,
            "x": 0.42,
            "y": 0.33,
            "sample_time": now_ms / 1000,
        },
    }
    return build_gesture_ws_payload(raw, now_ms=now_ms)


def publish_pick(container: RuntimeContainer, adapter: CesiumAcceptanceAdapter, request_id: str) -> dict:
    frame = gesture_frame(int(time.time() * 1000))
    assert "objectId" not in frame
    target = adapter.pick(frame["screen_x"], frame["screen_y"])
    assert target is not None
    payload = {
        **target,
        "screenX": frame["screen_x"],
        "screenY": frame["screen_y"],
        "confidence": frame["confidence"],
        "timestamp": frame["timestamp"],
    }
    container.handle_new_protocol_message({
        "type": "pointer.update",
        "requestId": request_id,
        "conversationId": CONVERSATION_ID,
        "sessionId": SESSION_ID,
        "payload": payload,
    }, CLIENT_ID)
    return payload


def speech(container: RuntimeContainer, text: str, request_id: str) -> dict | None:
    return container.handle_new_protocol_message({
        "type": "speech.transcript",
        "requestId": request_id,
        "conversationId": CONVERSATION_ID,
        "sessionId": SESSION_ID,
        "payload": {"text": text, "isFinal": True, "language": "zh"},
    }, CLIENT_ID)


def confirm(container: RuntimeContainer, task_id: str, request_id: str) -> dict:
    return container.handle_new_protocol_message({
        "type": "confirmation.response",
        "requestId": request_id,
        "conversationId": CONVERSATION_ID,
        "sessionId": SESSION_ID,
        "payload": {"taskId": task_id, "accepted": True},
    }, CLIENT_ID)


def result(container: RuntimeContainer, request_id: str, invoke: dict, output: dict) -> dict:
    action_name = invoke["payload"]["actionName"]
    payload = {
        "taskId": invoke["payload"]["taskId"],
        "actionName": action_name,
        "success": True,
        "output": output if action_name == "flood.runAnalysis" else {
            "success": True,
            "analysisId": output["analysisId"],
            "layerIds": [f"layer-{output['analysisId']}"],
            "renderedFeatureCount": 1,
            "undoToken": output["undoToken"],
        },
    }
    if action_name == "flood.showRange":
        payload["undoToken"] = output["undoToken"]
    return container.handle_new_protocol_message({
        "type": "action.result",
        "requestId": request_id,
        "correlationId": invoke["requestId"],
        "conversationId": CONVERSATION_ID,
        "sessionId": SESSION_ID,
        "payload": payload,
    }, CLIENT_ID)


def execute_task(
    container: RuntimeContainer,
    adapter: CesiumAcceptanceAdapter,
    confirmation: dict,
    prefix: str,
) -> tuple[str, list[dict], dict]:
    task_id = confirmation["payload"]["taskId"]
    first = confirm(container, task_id, f"{prefix}-confirm")
    first_output = adapter.execute(task_id, first["payload"]["actionName"], first["payload"]["arguments"])
    second = result(container, f"{prefix}-result-analysis", first, first_output)
    second_output = adapter.execute(task_id, second["payload"]["actionName"], second["payload"]["arguments"])
    completed = result(container, f"{prefix}-result-range", second, second_output)
    return task_id, [first, second], completed


def test_supported_correction_before_confirmation_keeps_one_task_and_never_executes_wrong_target():
    container, _ = runtime()
    adapter = CesiumAcceptanceAdapter()
    old = publish_pick(container, adapter, "pointer-wrong")
    confirmation = speech(container, GOLDEN_TEXT, "speech-wrong")
    task_id = confirmation["payload"]["taskId"]

    blocked = container.request_action_invoke(
        task_id,
        "invoke-before-confirmation",
        "flood.runAnalysis",
        confirmation["payload"]["arguments"],
        CLIENT_ID,
    )
    assert blocked["reason"] == "CONFIRMATION_REQUIRED"
    assert adapter.invocations == []

    correction = speech(container, "不是这里", "speech-correct-before-confirmation")
    assert correction["payload"]["taskId"] == task_id
    assert container.context_store.get_pointer(CLIENT_ID, SESSION_ID) is None

    adapter.pick_target = {
        "objectId": "region-picked-202",
        "objectType": "region",
        "displayName": "验收区域202",
    }
    new = publish_pick(container, adapter, "pointer-correct")
    second_confirmation = speech(container, GOLDEN_TEXT, "speech-correct")
    assert second_confirmation["payload"]["taskId"] == task_id
    assert second_confirmation["payload"]["arguments"]["target"]["objectId"] == new["objectId"]
    assert old["objectId"] not in json.dumps(second_confirmation, ensure_ascii=False)

    executed_task, invokes, completed = execute_task(container, adapter, second_confirmation, "corrected")
    assert executed_task == task_id
    assert [item["payload"]["actionName"] for item in invokes] == [
        "flood.runAnalysis", "flood.showRange",
    ]
    assert completed["payload"]["state"] == "COMPLETED"
    assert Counter(action for _, action, _ in adapter.invocations) == {
        "flood.runAnalysis": 1,
        "flood.showRange": 1,
    }
    assert {target for _, _, target in adapter.invocations} == {new["objectId"]}
    assert len(container.task_manager._tasks) == 1


def test_exact_requested_18_step_sequence_records_post_completion_task_boundary_and_undo():
    container, resolver = runtime()
    adapter = CesiumAcceptanceAdapter()
    request_ids: list[str] = []
    action_results: list[tuple[str, str, str]] = []

    first_target = publish_pick(container, adapter, "pointer-first")
    request_ids.append("pointer-first")
    first_confirmation = speech(container, GOLDEN_TEXT, "speech-first")
    request_ids.append("speech-first")
    assert first_confirmation["correlationId"] == "speech-first"
    assert first_confirmation["payload"]["rootTaskId"] == first_confirmation["payload"]["taskId"]
    assert first_confirmation["payload"]["revision"] == 1
    first_task, first_invokes, first_completed = execute_task(
        container, adapter, first_confirmation, "first"
    )
    request_ids.extend(["first-confirm", "first-result-analysis", "first-result-range"])
    action_results.extend([
        (first_task, "flood.runAnalysis", "first-result-analysis"),
        (first_task, "flood.showRange", "first-result-range"),
    ])
    assert first_completed["payload"]["state"] == "COMPLETED"
    assert first_completed["correlationId"] == "first-result-range"
    assert first_completed["payload"]["rootTaskId"] == first_task
    assert first_completed["payload"]["revision"] == 1

    correction = speech(container, "不是这里", "speech-post-completion-correction")
    request_ids.append("speech-post-completion-correction")
    assert correction["payload"]["errorCode"] == "FUSION_NO_TARGET"
    correction_task = correction["payload"]["taskId"]
    assert correction_task and correction_task != first_task
    assert correction["payload"]["rootTaskId"] == first_task
    assert correction["payload"]["parentTaskId"] == first_task
    assert correction["payload"]["revision"] == 2
    assert correction["payload"]["conversationId"] == CONVERSATION_ID
    assert correction["correlationId"] == "speech-post-completion-correction"
    assert container.context_store.get_pointer(CLIENT_ID, SESSION_ID) is None

    adapter.pick_target = {
        "objectId": "region-picked-303",
        "objectType": "region",
        "displayName": "验收区域303",
    }
    second_target = publish_pick(container, adapter, "pointer-second")
    request_ids.append("pointer-second")
    second_confirmation = speech(container, GOLDEN_TEXT, "speech-second")
    request_ids.append("speech-second")
    assert second_confirmation["correlationId"] == "speech-second"
    assert second_confirmation["payload"]["rootTaskId"] == first_task
    assert second_confirmation["payload"]["revision"] == 2
    second_task, second_invokes, second_completed = execute_task(
        container, adapter, second_confirmation, "second"
    )
    assert second_task == correction_task
    request_ids.extend(["second-confirm", "second-result-analysis", "second-result-range"])
    action_results.extend([
        (second_task, "flood.runAnalysis", "second-result-analysis"),
        (second_task, "flood.showRange", "second-result-range"),
    ])
    assert second_completed["payload"]["state"] == "COMPLETED"

    state_before_second_render = [f"analysis-{first_target['objectId']}"]
    undo = speech(container, "撤销上一步", "speech-undo")
    request_ids.append("speech-undo")
    assert undo["type"] == "action.invoke"
    assert undo["payload"]["actionName"] == "undo.flood.showRange"
    assert undo["payload"]["taskId"] == second_task
    assert undo["correlationId"] == "speech-undo"
    assert undo["payload"]["rootTaskId"] == first_task
    assert undo["payload"]["revision"] == 2
    assert container.undo_manager.get_undo(CLIENT_ID) is not None
    adapter.undo(undo["payload"]["undoToken"])
    undo_ack = container.handle_new_protocol_message({
        "type": "action.result", "requestId": "undo-provider-result",
        "correlationId": undo["requestId"],
        "payload": {"taskId": second_task, "actionName": "undo.flood.showRange", "success": True},
    }, CLIENT_ID)
    assert undo_ack["type"] == "task.undo.ack"
    assert undo_ack["correlationId"] == "speech-undo"
    assert container.undo_manager.get_undo(CLIENT_ID) is None
    assert adapter.layers == state_before_second_render

    assert first_task != second_task
    assert len(container.task_manager._tasks) == 2
    first_record = container.task_manager.get_task(first_task)
    second_record = container.task_manager.get_task(second_task)
    assert second_record.conversation_id == first_record.conversation_id
    assert second_record.root_task_id == first_record.root_task_id
    assert second_record.parent_task_id == first_record.task_id
    assert (first_record.revision, second_record.revision) == (1, 2)
    assert [item[1] for item in action_results] == [
        "flood.runAnalysis", "flood.showRange",
        "flood.runAnalysis", "flood.showRange",
    ]
    assert len(request_ids) == len(set(request_ids))
    assert all(invoke["payload"]["taskId"] == first_task for invoke in first_invokes)
    assert all(invoke["payload"]["taskId"] == second_task for invoke in second_invokes)
    for invoke in [*first_invokes, *second_invokes]:
        payload = invoke["payload"]
        assert invoke["requestId"].startswith("invoke-")
        assert invoke["idempotencyKey"] == payload["idempotencyKey"]
        assert payload["idempotencyKey"] == (
            f"{payload['taskId']}:{payload['revision']}:{payload['actionName']}"
        )
    assert [call[0] for call in resolver.calls] == [GOLDEN_TEXT, GOLDEN_TEXT]
    assert [target for _, _, target in adapter.invocations] == [
        first_target["objectId"], first_target["objectId"],
        second_target["objectId"], second_target["objectId"],
    ]
    assert all(container.task_manager.get_task(task).current_state == TaskState.COMPLETED
               for task in (first_task, second_task))
    lifecycle = container.get_lifecycle_events(CONVERSATION_ID)
    required_log_fields = {
        "conversation_id", "root_task_id", "task_id", "parent_task_id",
        "revision", "request_id", "correlation_id", "action_name", "state",
    }
    assert lifecycle
    assert all(required_log_fields <= event.keys() for event in lifecycle)
    result_events = [event for event in lifecycle if event["event"] == "action.result"]
    invoke_events = [event for event in lifecycle if event["event"] == "action.invoke"]
    assert len(result_events) == len(invoke_events) == 4
    assert {event["correlation_id"] for event in result_events} == {
        event["request_id"] for event in invoke_events
    }
    assert Counter((event["task_id"], event["action_name"]) for event in invoke_events) == {
        (first_task, "flood.runAnalysis"): 1,
        (first_task, "flood.showRange"): 1,
        (second_task, "flood.runAnalysis"): 1,
        (second_task, "flood.showRange"): 1,
    }
    event_names = [event["event"] for event in lifecycle]
    assert event_names.index("task.status") < event_names.index("task.revision.created")
    revision_event = next(
        event for event in lifecycle if event["event"] == "task.revision.created"
    )
    assert revision_event["task_id"] == second_task
    assert revision_event["parent_task_id"] == first_task
    assert revision_event["root_task_id"] == first_task
    assert revision_event["revision"] == 2
    assert container.task_manager.transition(first_task, TaskState.EXECUTING) is False


def test_action_result_requires_exact_invoke_correlation_without_consuming_the_result_slot():
    container, _ = runtime()
    adapter = CesiumAcceptanceAdapter()
    publish_pick(container, adapter, "pointer-correlation")
    confirmation = speech(container, GOLDEN_TEXT, "speech-correlation")
    task_id = confirmation["payload"]["taskId"]
    invoke = confirm(container, task_id, "confirm-correlation")
    output = adapter.execute(task_id, "flood.runAnalysis", invoke["payload"]["arguments"])

    rejected = container.handle_new_protocol_message({
        "type": "action.result",
        "requestId": "result-wrong-correlation",
        "correlationId": "invoke-not-the-owner",
        "conversationId": CONVERSATION_ID,
        "sessionId": SESSION_ID,
        "payload": {
            "taskId": task_id,
            "actionName": "flood.runAnalysis",
            "success": True,
            "output": output,
        },
    }, CLIENT_ID)
    assert rejected["payload"]["errorCode"] == "CORRELATION_MISMATCH"
    assert rejected["correlationId"] == "result-wrong-correlation"
    assert container.task_manager.get_task(task_id).current_state == TaskState.EXECUTING

    accepted = result(container, "result-correct-correlation", invoke, output)
    assert accepted["type"] == "action.invoke"
    assert accepted["payload"]["actionName"] == "flood.showRange"
    assert accepted["correlationId"] == "result-correct-correlation"
