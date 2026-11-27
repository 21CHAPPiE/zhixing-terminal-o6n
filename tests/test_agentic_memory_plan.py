"""Agentic upgrades of the voice chain: controlled multi-turn memory and one-sentence plans.

AGENT_MEMORY_ENABLED: the terminal page and the dashboard share the last few turns (text only);
"重新开始"/standby/idle clears them; memory never re-authorises a write.
AGENT_PLAN_ENABLED: up to 3 whitelisted steps run one by one, each with its own schema check and
confirmation; any refusal, timeout or failure stops the rest; single requests are unchanged.
"""
from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime.agent_memory import ConversationMemory, MemoryTurn, is_memory_reset  # noqa: E402
from src.assistant_runtime.agent_plan import PlanRejected, parse_steps  # noqa: E402
from src.assistant_runtime.intent_resolver_adapter import (  # noqa: E402
    FROZEN_ACTION_NAMES, IntentResolverAdapter)
from src.assistant_runtime.protocol import ActionDescriptor  # noqa: E402
from src.assistant_runtime.runtime_container import RuntimeContainer  # noqa: E402

DASH, DASH_SESSION = "business-dashboard", "local-dash"
TERM, TERM_SESSION = "o6n-local-terminal", "local-term"

XUEFENG_CARD = {"name": "薛峰水库", "status": "暂无结构化预警", "level": 912.98, "levelUnit": "m",
                "inflow": 167, "inflowUnit": "m³/s", "levelText": "912.98 m",
                "inflowText": "167 m³/s", "dataSource": "演示数据", "isDemo": True}
GUXIAN_CARD = {**XUEFENG_CARD, "name": "古贤水利枢纽", "level": 617.2, "inflow": 1203,
               "levelText": "617.2 m", "inflowText": "1203 m³/s"}
TARGETS = [
    {"objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库", "aliases": ["薛峰"],
     "card": XUEFENG_CARD},
    {"objectId": "h1", "objectType": "reservoir", "displayName": "古贤水利枢纽",
     "aliases": ["古贤水库"], "card": GUXIAN_CARD},
]
XUEFENG = {"objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库"}
CHAT = {"intent": "query", "actionName": "", "confidence": 0.9,
        "chatReply": "薛峰水库当前水位912.98 m（演示数据）。", "speech": "薛峰水库水位912.98米。",
        "thought": "用户问薛峰水库水位，用卡片数据回答。"}


class Scripted:
    """Stands in for the LLM: returns queued replies and records the context it was given."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, text, context):
        self.calls.append((text, deepcopy(context)))
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_ENABLED", "true")
    monkeypatch.setenv("AGENT_PLAN_ENABLED", "true")
    monkeypatch.delenv("AGENT_MEMORY_MAX_TURNS", raising=False)
    monkeypatch.delenv("AGENT_MEMORY_IDLE_S", raising=False)


def runtime(resolver, **kwargs):
    rt = RuntimeContainer(enabled=True, intent_resolver=IntentResolverAdapter(resolver=resolver), **kwargs)
    catalog = json.loads((ROOT / "schemas/actions/catalog.json").read_text("utf-8"))
    common = json.loads((ROOT / "schemas/actions/common.schema.json").read_text("utf-8"))
    rt.action_catalog.register_actions(DASH, [
        ActionDescriptor(
            name=action["name"], description=action["description"],
            inputSchema={**common["$defs"][action["inputSchema"]["$ref"].rsplit("/", 1)[-1]],
                         "$defs": common["$defs"]},
            riskLevel=action["riskLevel"],
        ) for action in catalog["actions"]
    ])
    rt.start()
    rt.client_registry.register(DASH, DASH_SESSION, role="business_dashboard")
    rt.client_registry.register(TERM, TERM_SESSION, role="local_terminal")
    send(rt, DASH, DASH_SESSION, "context.update",
         {"route": "/", "clientRole": "business_dashboard", "selectableTargets": TARGETS})
    return rt


def send(rt, client, session, msg_type, payload, request_id=""):
    return rt.handle_new_protocol_message(
        {"type": msg_type, "sessionId": session, "requestId": request_id, "payload": payload}, client)


_counter = iter(range(10_000))


def say(rt, text, client=TERM, session=TERM_SESSION):
    return send(rt, client, session, "speech.transcript", {"text": text, "isFinal": True},
                f"speech-{next(_counter)}")


def analysis(target):
    return {"analysisId": f"analysis-{target['objectId']}", "target": target, "horizonHours": 6,
            "source": {"kind": "fastapi", "service": "test", "endpoint": "/t", "requestId": "t"},
            "range": {"type": "FeatureCollection", "features": [{
                "type": "Feature", "id": "r", "geometry": {"type": "Polygon",
                "coordinates": [[[110.0, 34.0], [110.1, 34.0], [110.0, 34.0]]]},
                "properties": {"timestepHours": 6, "riskLevel": "low"}}]},
            "metrics": {"riskLevel": "low", "maxInundationAreaKm2": 0.1,
                        "generatedAt": "2026-11-26T00:00:00Z"}}


def result(rt, invoke, success=True, undo_token="", error=""):
    payload = invoke["payload"]
    output = {"ok": True}
    if payload["actionName"] == "flood.runAnalysis":
        output = {"analysis": analysis(payload["arguments"]["target"])}
    return rt.handle_new_protocol_message({
        "type": "action.result", "requestId": f"res-{next(_counter)}",
        "correlationId": invoke["requestId"], "sessionId": DASH_SESSION,
        "payload": {"taskId": payload["taskId"], "actionName": payload["actionName"],
                    "success": success, "summary": f"{payload['actionName']} 完成",
                    "output": output, "error": error, "undoToken": undo_token},
    }, DASH)


def confirm(rt, confirmation, accepted=True):
    return send(rt, TERM, TERM_SESSION, "confirmation.response",
                {"taskId": confirmation["payload"]["taskId"], "accepted": accepted},
                f"cf-{next(_counter)}")


def memory_of(rt):
    return rt.conversation_memory.prompt_view(rt._memory_key(TERM, TERM_SESSION))


# ── memory: unit ─────────────────────────────────────────────────────────────

def test_memory_keeps_only_the_last_six_turns():
    memory = ConversationMemory(max_turns=6)
    for index in range(8):
        memory.add_turn("k", MemoryTurn(user=f"第{index}句"))
    assert [turn["user"] for turn in memory.prompt_view("k")] == [f"第{i}句" for i in range(2, 8)]


def test_memory_expires_after_idle_timeout():
    now = [1000.0]
    memory = ConversationMemory(idle_timeout_s=300, clock=lambda: now[0])
    memory.add_turn("k", MemoryTurn(user="薛峰水库现在水位多少", target=XUEFENG))
    now[0] += 299
    assert memory.last_target("k") == XUEFENG
    now[0] += 302
    assert memory.prompt_view("k") == [] and memory.last_target("k") is None


@pytest.mark.parametrize("text", ["重新开始", "好的，清空记忆吧", "进入待机", "忘掉刚才的"])
def test_reset_phrases_are_whole_sentences(text):
    assert is_memory_reset(text)


@pytest.mark.parametrize("text", ["重新开始分析薛峰水库", "记忆里薛峰水库水位多少"])
def test_ordinary_sentences_do_not_reset(text):
    assert not is_memory_reset(text)


# ── memory: runtime ──────────────────────────────────────────────────────────

def test_follow_up_question_keeps_the_same_reservoir_and_its_card():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    first = say(rt, "薛峰水库现在水位多少")
    assert first["type"] == "task.status" and first["payload"]["state"] == "COMPLETED"
    _, context = llm.calls[0]
    assert context["resolvedTarget"]["objectId"] == "h8"       # named in the sentence
    assert context["targetCard"]["level"] == 912.98            # same card as on screen
    assert all("card" not in t for t in context["pageContext"]["selectableTargets"])

    say(rt, "那入库流量呢")
    _, context = llm.calls[1]
    assert context["resolvedTarget"] is None                   # hint only, never a bound target
    assert context["memoryTarget"]["displayName"] == "薛峰水库"
    assert context["targetCard"]["inflow"] == 167
    assert context["conversationMemory"][0]["user"] == "薛峰水库现在水位多少"
    assert context["conversationMemory"][0]["object"] == "薛峰水库"


def test_that_reservoir_without_pointing_uses_memory_instead_of_failing():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少")
    response = say(rt, "刚才那个水库的入库流量是多少")
    assert response["payload"].get("errorCode") != "FUSION_NO_TARGET"
    assert llm.calls[-1][1]["resolvedTarget"]["objectId"] == "h8"


def test_this_reservoir_still_needs_pointing_even_with_memory():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少")
    response = say(rt, "这个水库现在什么状态")        # "这个" = what is pointed at now
    assert response["payload"]["errorCode"] == "FUSION_NO_TARGET"
    assert len(llm.calls) == 1


def test_newly_named_reservoir_replaces_the_remembered_one():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少")
    say(rt, "古贤水库的水位呢")
    assert llm.calls[-1][1]["resolvedTarget"]["objectId"] == "h1"
    say(rt, "刚才那个水库的入库流量是多少")
    assert llm.calls[-1][1]["resolvedTarget"]["objectId"] == "h1"


def test_terminal_page_and_dashboard_share_one_memory():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少", client=TERM, session=TERM_SESSION)
    say(rt, "那入库流量呢", client=DASH, session=DASH_SESSION)
    assert llm.calls[-1][1]["memoryTarget"]["objectId"] == "h8"


def test_restart_phrase_clears_memory_without_calling_the_llm():
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少")
    response = say(rt, "重新开始")
    assert len(llm.calls) == 1
    assert response["type"] == "task.status" and "清空" in response["payload"]["summary"]
    assert memory_of(rt) == []
    say(rt, "那入库流量呢")
    assert llm.calls[-1][1]["conversationMemory"] == []
    assert llm.calls[-1][1]["memoryTarget"] is None
    assert "recentTurns" not in llm.calls[-1][1]["pageContext"]   # old transcript not leaked


def test_standby_from_the_page_clears_memory():
    rt = runtime(Scripted(CHAT))
    say(rt, "薛峰水库现在水位多少")
    send(rt, TERM, TERM_SESSION, "context.update", {"conversationReset": 1})
    assert memory_of(rt) == []


def test_memory_turns_hold_text_only_and_track_action_outcome():
    select = {"intent": "select", "actionName": "cesium.selectObject", "confidence": 0.9,
              "arguments": {"target": XUEFENG}}
    rt = runtime(Scripted(select))
    invoke = say(rt, "选中薛峰水库")
    assert invoke["type"] == "action.invoke"
    assert memory_of(rt)[0]["actions"] == ["选中薛峰水库（执行中）"]
    result(rt, invoke, undo_token="u-select")
    assert memory_of(rt)[0]["actions"] == ["选中薛峰水库（已完成）"]
    undo = say(rt, "撤销")
    rt.handle_new_protocol_message({"type": "action.result", "requestId": "undo-res",
        "correlationId": undo["requestId"], "sessionId": DASH_SESSION,
        "payload": {"taskId": undo["payload"]["taskId"], "actionName": undo["payload"]["actionName"],
                    "success": True}}, DASH)
    assert memory_of(rt)[0]["actions"] == ["选中薛峰水库（已撤销）"]
    for turn in memory_of(rt):
        for value in turn.values():
            assert isinstance(value, str) or all(isinstance(item, str) for item in value)


def test_memory_never_re_runs_a_confirmed_write():
    run = {"intent": "analyse", "actionName": "flood.runAnalysis", "confidence": 0.9,
           "arguments": {"target": XUEFENG}}
    llm = Scripted(run)
    rt = runtime(llm)
    confirmation = say(rt, "分析薛峰水库淹没风险")
    assert confirmation["type"] == "confirmation.request"
    invoke = confirm(rt, confirmation)
    assert invoke["type"] == "action.invoke"
    show = result(rt, invoke)
    assert show["payload"]["actionName"] == "flood.showRange"
    result(rt, show)
    assert "已完成" in memory_of(rt)[0]["actions"][0]
    prompt_memory = json.dumps(llm.calls[-1][1].get("conversationMemory"), ensure_ascii=False)
    assert "confirm-" not in prompt_memory and "analysis-" not in prompt_memory

    again = say(rt, "再分析一次")
    assert again["type"] == "confirmation.request"            # asked again, not executed
    assert "confirm-" not in json.dumps(llm.calls[-1][1]["conversationMemory"], ensure_ascii=False)
    direct = rt.request_action_invoke(again["payload"]["taskId"], "direct", "flood.runAnalysis",
                                      again["payload"]["arguments"], DASH)
    assert direct["allowed"] is False and direct["error_code"] == "CONFIRMATION_REQUIRED"


def test_memory_switch_off_restores_the_old_chain(monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_ENABLED", "false")
    llm = Scripted(CHAT)
    rt = runtime(llm)
    say(rt, "薛峰水库现在水位多少")
    assert llm.calls[0][1]["resolvedTarget"] is None and "conversationMemory" not in llm.calls[0][1]
    response = say(rt, "刚才那个水库的入库流量是多少")
    assert response["payload"]["errorCode"] == "FUSION_NO_TARGET"
    reset = say(rt, "重新开始")      # not a command when memory is off: goes to the LLM as before
    assert len(llm.calls) == 2 and reset["type"] == "task.status"


# ── plan: parsing ────────────────────────────────────────────────────────────

def test_parse_rejects_more_than_three_steps():
    steps = [{"actionName": "ui.openPanel", "arguments": {}}] * 4
    with pytest.raises(PlanRejected) as error:
        parse_steps(steps, FROZEN_ACTION_NAMES)
    assert error.value.code == "INTENT_PLAN_TOO_LONG"


def test_parse_rejects_unregistered_action():
    with pytest.raises(PlanRejected) as error:
        parse_steps([{"actionName": "ui.openPanel"}, {"actionName": "system.shutdown"}],
                     FROZEN_ACTION_NAMES)
    assert error.value.code == "INTENT_PLAN_INVALID" and "第2步" in error.value.message


def test_parse_drops_show_range_right_after_run_analysis():
    steps = parse_steps([{"actionName": "flood.runAnalysis", "arguments": {}},
                         {"actionName": "flood.showRange", "arguments": {}}], FROZEN_ACTION_NAMES)
    assert [name for name, _ in steps] == ["flood.runAnalysis"]


def test_parse_turns_show_range_without_analysis_into_run_analysis():
    steps = parse_steps([{"actionName": "cesium.selectObject", "arguments": {"target": XUEFENG}},
                         {"actionName": "flood.showRange", "arguments": {"target": XUEFENG, "x": 1}}],
                        FROZEN_ACTION_NAMES)
    assert steps[1] == ("flood.runAnalysis", {"target": XUEFENG})


def test_named_reservoir_reply_without_its_figures_is_not_tagged_as_demo():
    reply = {**CHAT, "chatReply": "当前没有调蓄面板，可以打开薛峰水库的淹没分析面板。", "speech": "没有调蓄面板。"}
    rt = runtime(Scripted(reply))
    response = say(rt, "打开薛峰水库调蓄面板")
    assert "演示" not in response["payload"]["summary"]
    quoted = runtime(Scripted({**CHAT, "chatReply": "薛峰水库水位912.98 m。", "speech": "水位912.98米"}))
    assert "演示" in say(quoted, "薛峰水库现在水位多少")["payload"]["summary"]


# ── plan: runtime ────────────────────────────────────────────────────────────

THREE_STEPS = {
    "intent": "compound", "actionName": "", "confidence": 0.9, "thought": "三件事按顺序做。",
    "plan": "先选中薛峰水库，再打开淹没分析面板，最后分析淹没范围",
    "steps": [
        {"actionName": "cesium.selectObject", "arguments": {"target": XUEFENG}},
        {"actionName": "ui.openPanel", "arguments": {"panelId": "flood-analysis"}},
        {"actionName": "flood.runAnalysis", "arguments": {"target": XUEFENG}},
        {"actionName": "flood.showRange", "arguments": {}},
    ],
}


def statuses(message):
    return [step["status"] for step in message["payload"]["plan"]["steps"]]


def test_three_step_plan_runs_in_order_with_confirmation_for_the_write():
    rt = runtime(Scripted(THREE_STEPS))
    first = say(rt, "选中薛峰水库，打开淹没分析面板，再显示淹没范围")
    assert first["type"] == "action.invoke" and first["payload"]["actionName"] == "cesium.selectObject"
    progress = first["_followUps"][0]
    assert progress["_targetClientId"] == TERM and progress["payload"]["state"] == "EXECUTING"
    assert progress["payload"]["output"]["thought"] == "三件事按顺序做。"
    assert statuses(progress) == ["running", "planned", "planned"]

    done1 = result(rt, first, undo_token="u1")
    assert done1["payload"]["state"] == "COMPLETED" and done1["_targetClientId"] == TERM
    invoke2 = done1["_followUps"][0]
    assert invoke2["type"] == "action.invoke" and invoke2["payload"]["actionName"] == "ui.openPanel"
    assert invoke2["payload"]["rootTaskId"] == first["payload"]["rootTaskId"]
    assert statuses(done1) == ["done", "running", "planned"]

    done2 = result(rt, invoke2, undo_token="u2")
    confirmation = done2["_followUps"][0]
    assert confirmation["type"] == "confirmation.request" and confirmation["_targetClientId"] == TERM
    assert confirmation["payload"]["humanReadableSummary"].startswith("计划第3/3步：")
    assert statuses(confirmation) == ["done", "done", "confirming"]

    invoke3 = confirm(rt, confirmation)
    assert invoke3["payload"]["actionName"] == "flood.runAnalysis"
    show = result(rt, invoke3)
    assert show["payload"]["actionName"] == "flood.showRange"
    final = result(rt, show, undo_token="u3")
    assert final["payload"]["plan"]["state"] == "done" and statuses(final) == ["done"] * 3
    assert "_followUps" not in final
    assert "已完成" in memory_of(rt)[0]["actions"][2]

    undo = say(rt, "撤销")                                      # only the most recent step
    assert undo["payload"]["actionName"] == "undo.flood.showRange"
    assert undo["payload"]["taskId"] == show["payload"]["taskId"]


def test_failed_step_stops_the_rest():
    rt = runtime(Scripted(THREE_STEPS))
    first = say(rt, "选中薛峰水库，打开淹没分析面板，再显示淹没范围")
    invoke2 = result(rt, first)["_followUps"][0]
    failure = result(rt, invoke2, success=False, error="PANEL_OPEN_FAILED")
    assert failure["type"] == "task.error" and failure["_targetClientId"] == TERM
    assert "计划第2/3步" in failure["payload"]["errorMessage"]
    assert "后续1步已停止" in failure["payload"]["errorMessage"]
    assert statuses(failure) == ["done", "failed", "skipped"]
    assert "_followUps" not in failure
    assert rt._plans == {}


def test_denied_confirmation_stops_the_rest():
    plan = {**THREE_STEPS, "steps": [
        {"actionName": "cesium.selectObject", "arguments": {"target": XUEFENG}},
        {"actionName": "flood.runAnalysis", "arguments": {"target": XUEFENG}},
        {"actionName": "ui.openPanel", "arguments": {"panelId": "flood-analysis"}},
    ]}
    rt = runtime(Scripted(plan))
    first = say(rt, "选中薛峰水库，分析淹没，再打开面板")
    confirmation = result(rt, first)["_followUps"][0]
    assert confirmation["type"] == "confirmation.request"
    cancelled = confirm(rt, confirmation, accepted=False)
    assert cancelled["payload"]["state"] == "CANCELLED"
    assert statuses(cancelled) == ["done", "cancelled", "skipped"]
    assert "没有执行" in cancelled["payload"]["summary"]
    assert "_followUps" not in cancelled


def test_confirmation_timeout_stops_the_rest():
    plan = {**THREE_STEPS, "steps": [
        {"actionName": "flood.runAnalysis", "arguments": {"target": XUEFENG}},
        {"actionName": "ui.openPanel", "arguments": {"panelId": "flood-analysis"}},
    ]}
    rt = runtime(Scripted(plan), confirmation_timeout_s=0)
    confirmation = say(rt, "分析薛峰水库淹没再打开面板")
    assert confirmation["type"] == "confirmation.request"
    assert confirmation["payload"]["thought"] == "三件事按顺序做。"
    [expired] = rt.expire_confirmations()
    assert expired["payload"]["errorCode"] == "CONFIRMATION_EXPIRED"
    assert statuses(expired) == ["expired", "skipped"]
    assert rt._plans == {}


def test_plan_over_three_steps_runs_nothing():
    steps = [{"actionName": "ui.openPanel", "arguments": {}}] * 4
    rt = runtime(Scripted({**THREE_STEPS, "steps": steps}))
    response = say(rt, "打开面板四次")
    assert response["type"] == "task.error" and response["payload"]["errorCode"] == "INTENT_PLAN_TOO_LONG"
    assert rt.task_manager.get_current_task(TERM, TERM_SESSION) is None


def test_plan_with_unregistered_action_runs_nothing():
    steps = [{"actionName": "cesium.selectObject", "arguments": {"target": XUEFENG}},
             {"actionName": "ui.deleteEverything", "arguments": {}}]
    rt = runtime(Scripted({**THREE_STEPS, "steps": steps}))
    response = say(rt, "选中薛峰水库再删掉所有")
    assert response["payload"]["errorCode"] == "INTENT_PLAN_INVALID"
    assert rt.task_manager.get_current_task(TERM, TERM_SESSION) is None


def test_plan_with_invalid_step_arguments_runs_nothing():
    steps = [{"actionName": "ui.openPanel", "arguments": {"panelId": "flood-analysis"}},
             {"actionName": "ui.clearAnalysis", "arguments": {}}]     # analysisId unknown
    rt = runtime(Scripted({**THREE_STEPS, "steps": steps}))
    response = say(rt, "打开面板再清除分析")
    assert response["payload"]["errorCode"] == "SCHEMA_INVALID"
    assert "计划第2步" in response["payload"]["errorMessage"]


@pytest.mark.parametrize("plan_flag", ["true", "false"])
def test_single_step_request_is_unchanged(monkeypatch, plan_flag):
    monkeypatch.setenv("AGENT_PLAN_ENABLED", plan_flag)
    select = {"intent": "select", "actionName": "cesium.selectObject", "confidence": 0.9,
              "arguments": {"target": XUEFENG}}
    rt = runtime(Scripted(select))
    invoke = say(rt, "选中薛峰水库")
    assert invoke["type"] == "action.invoke" and "_followUps" not in invoke
    assert invoke["payload"]["arguments"] == {"target": XUEFENG}
    done = result(rt, invoke)
    assert done["payload"]["state"] == "COMPLETED" and "plan" not in done["payload"]


def test_one_step_plan_is_an_ordinary_request():
    one = {"intent": "x", "actionName": "", "confidence": 0.9,
           "steps": [{"actionName": "cesium.selectObject", "arguments": {"target": XUEFENG}}]}
    rt = runtime(Scripted(one))
    invoke = say(rt, "选中薛峰水库")
    assert invoke["type"] == "action.invoke" and "_followUps" not in invoke


def test_plan_switch_off_ignores_steps(monkeypatch):
    monkeypatch.setenv("AGENT_PLAN_ENABLED", "false")
    rt = runtime(Scripted(THREE_STEPS))
    response = say(rt, "选中薛峰水库，打开淹没分析面板，再显示淹没范围")
    assert response["type"] == "task.error" and response["payload"]["errorCode"] == "INTENT_NOT_ACTIONABLE"


def test_cancel_during_plan_stops_it():
    rt = runtime(Scripted(THREE_STEPS))
    first = say(rt, "选中薛峰水库，打开淹没分析面板，再显示淹没范围")
    cancelled = say(rt, "取消")
    assert cancelled["payload"]["state"] == "CANCELLED"
    assert statuses(cancelled) == ["cancelled", "skipped", "skipped"]
    assert result(rt, first) is None                            # late result starts nothing
