from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter


SYYC_ACTIONS = [
    "ui.navigate",
    "simulation.playback",
    "bim.inspectConflict",
    "bim.focus",
    "bim.camera",
    "dag.step",
    "decision.inspect",
    "decision.applyV2",
]


def test_syyc_rules_resolve_without_external_llm():
    resolver = IntentResolverAdapter()
    context = {
        "allowedActions": SYYC_ACTIONS,
        "clientRole": "syyc-dashboard",
        "pageContext": {"selectedComponent": "W03", "planVersion": "V1"},
    }

    inspect = resolver.resolve("检查 W03 堆场是否阻塞", context)
    assert inspect.success is True
    assert inspect.action_name == "bim.inspectConflict"
    assert inspect.arguments == {"componentId": "W03", "yardId": "Y-B04"}

    apply_v2 = resolver.resolve("就用推荐方案", context)
    assert apply_v2.success is True
    assert apply_v2.action_name == "decision.applyV2"


def test_syyc_rules_never_escape_registered_action_catalog():
    resolver = IntentResolverAdapter()
    resolution = resolver.resolve("就用推荐方案", {
        "allowedActions": ["decision.inspect"],
        "pageContext": {},
    })
    assert resolution.success is False
    assert resolution.error_code in {"INTENT_NOT_ACTIONABLE", "INTENT_RESOLUTION_FAILED"}


def test_construction_context_is_session_scoped_and_history_is_bounded():
    store = ContextStore()
    store.update_context("client", {
        "clientRole": "syyc-dashboard",
        "conversationId": "conversation-a",
        "simulationTime": "10:29",
        "planVersion": "V1",
        "selectedBuilding": "4#",
        "selectedFloor": "4F",
        "selectedComponent": "W03",
        "selectedTask": "4F7-INBOUND-W03",
        "selectedEvent": "EVT-019",
        "pendingConfirmationTaskId": "task-v2",
        "recentActions": [f"action-{index}" for index in range(20)],
    }, "session-a")
    for index in range(20):
        store.update_speech("client", {"text": f"turn-{index}", "isFinal": True}, "session-a")

    snapshot = store.get_snapshot("client", "session-a")
    assert snapshot["conversationId"] == "conversation-a"
    assert snapshot["simulationTime"] == "10:29"
    assert snapshot["planVersion"] == "V1"
    assert snapshot["selectedComponent"] == "W03"
    assert snapshot["pendingConfirmationTaskId"] == "task-v2"
    assert len(snapshot["recentActions"]) == 8
    assert len(snapshot["recentTurns"]) == 12
    assert "turn-0" in snapshot["rollingSummary"]
    assert store.get_snapshot("client", "session-b") == {}

