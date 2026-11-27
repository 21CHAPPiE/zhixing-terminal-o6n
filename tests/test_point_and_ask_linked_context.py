"""“指着问”：业务大屏负责手势指向/握拳锁定，终端页负责语音。

两个页面以不同的 clientId 连到同一块板子的 Runtime。修复前 Runtime 按客户端分别保存上下文，
终端页说“这个水库现在什么状态”时找不到大屏上锁定的目标（FUSION_NO_TARGET，大模型都不会被调用）。
现在终端页的语音请求可以只读地看到大屏的锁定目标、指向和页面状态；安全规则不变。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.fusion import MultimodalFusionEngine
from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter
from src.assistant_runtime.protocol import ActionDescriptor
from src.assistant_runtime.runtime_container import RuntimeContainer

DASH, DASH_SESSION = "business-dashboard", "local-dash"
TERM, TERM_SESSION = "o6n-local-terminal", "local-term"

# 悬停卡片数据：apps/guxian_vue/src/services/reservoirCardData.js 对薛峰水库目录数据的输出
XUEFENG_CARD = {
    "name": "薛峰水库", "status": "暂无结构化预警", "level": 912.98, "levelUnit": "m",
    "inflow": 167, "inflowUnit": "m³/s", "levelText": "912.98 m", "inflowText": "167 m³/s",
    "dataSource": "演示数据", "isDemo": True,
}
XUEFENG = {"type": "reservoir", "id": "xuefeng", "objectId": "h8", "objectType": "reservoir",
           "name": "薛峰水库", "card": XUEFENG_CARD, "data": {"snapshot": {"level": 912.98}}}


class Recorder:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or {"intent": "query_status", "actionName": "", "confidence": 0.9,
                               "chatReply": "薛峰水库当前水位912.98 m，入库流量167 m³/s，暂无结构化预警。",
                               "speech": "薛峰水库水位912.98米，入库167立方米每秒。"}

    def __call__(self, text, context):
        self.calls.append((text, context))
        return self.reply


def runtime(resolver):
    rt = RuntimeContainer(enabled=True, intent_resolver=IntentResolverAdapter(resolver=resolver))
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
    # 与真实页面一致：握手时带 clientRole（LocalWSServer 写入 client_registry），页面也会上报 context.update
    rt.client_registry.register(DASH, DASH_SESSION, role="business_dashboard")
    rt.client_registry.register(TERM, TERM_SESSION, role="local_terminal")
    send(rt, DASH, DASH_SESSION, "context.update", {
        "route": "/", "clientRole": "business_dashboard",
        "selectableTargets": [{"objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库"}]})
    return rt


def send(rt, client, session, msg_type, payload, request_id=""):
    return rt.handle_new_protocol_message(
        {"type": msg_type, "sessionId": session, "requestId": request_id, "payload": payload}, client)


def dashboard_points(rt, confidence=0.95):
    send(rt, DASH, DASH_SESSION, "pointer.update", {
        "objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库",
        "screenX": 640, "screenY": 360, "confidence": confidence, "timestamp": int(time.time() * 1000)})


def dashboard_locks(rt, target=XUEFENG):
    send(rt, DASH, DASH_SESSION, "context.update", {
        "clientRole": "business_dashboard", "multimodalTarget": target, "hoverTarget": target})


def terminal_says(rt, text, request_id="speech-1"):
    return send(rt, TERM, TERM_SESSION, "speech.transcript",
                {"text": text, "isFinal": True, "language": "zh"}, request_id)


def test_dashboard_lock_plus_terminal_question_resolves_to_xuefeng():
    resolver = Recorder()
    rt = runtime(resolver)
    dashboard_points(rt)
    dashboard_locks(rt)

    response = terminal_says(rt, "这个水库现在什么状态")

    assert len(resolver.calls) == 1
    _, context = resolver.calls[0]
    assert context["resolvedTarget"] == {"objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库"}
    assert context["targetCard"]["level"] == 912.98 and context["targetCard"]["inflow"] == 167
    assert context["targetCard"]["dataSource"] == "演示数据"
    linked = context["pageContext"]["linkedPages"][0]
    assert linked["clientRole"] == "business_dashboard"
    assert linked["lockedTarget"]["displayName"] == "薛峰水库"
    assert response["type"] == "task.status" and response["payload"]["state"] == "COMPLETED"
    # 演示数据必须在回答里说明（大模型漏写时由 Runtime 补上）
    assert "演示数据" in response["payload"]["summary"]
    assert "演示数据" in response["payload"]["output"]["speech"]
    rt.stop()


def test_lock_stays_valid_after_the_hand_leaves_and_the_window_passes():
    resolver = Recorder()
    rt = runtime(resolver)
    dashboard_points(rt)
    dashboard_locks(rt)
    send(rt, DASH, DASH_SESSION, "pointer.update", {  # 手离开：大屏发出清空指向
        "objectId": "", "objectType": "", "displayName": "", "screenX": 0, "screenY": 0,
        "confidence": 0, "timestamp": int(time.time() * 1000)})
    rt.context_store.get_context(DASH, DASH_SESSION).last_pointer_time = time.time() - 30

    terminal_says(rt, "这个水库现在什么状态")

    assert resolver.calls[0][1]["resolvedTarget"]["displayName"] == "薛峰水库"
    rt.stop()


def test_unlocked_pointer_resolves_only_inside_the_fusion_window():
    resolver = Recorder()
    rt = runtime(resolver)
    send(rt, DASH, DASH_SESSION, "context.update", {"clientRole": "business_dashboard", "hoverTarget": XUEFENG})
    dashboard_points(rt)

    terminal_says(rt, "这个水库现在什么状态", "speech-1")
    assert resolver.calls[0][1]["resolvedTarget"]["displayName"] == "薛峰水库"
    assert resolver.calls[0][1]["targetCard"]["inflowText"] == "167 m³/s"  # 悬停卡片同一份数据

    rt.context_store.get_context(DASH, DASH_SESSION).last_pointer_time = time.time() - 2
    expired = terminal_says(rt, "这个水库现在什么状态", "speech-2")
    assert expired["payload"]["errorCode"] == "FUSION_WINDOW_EXPIRED"
    assert len(resolver.calls) == 1
    rt.stop()


def test_unlock_removes_the_target():
    resolver = Recorder()
    rt = runtime(resolver)
    dashboard_locks(rt)
    send(rt, DASH, DASH_SESSION, "context.update", {
        "clientRole": "business_dashboard", "multimodalTarget": None, "hoverTarget": None})

    response = terminal_says(rt, "这个水库现在什么状态")

    assert response["payload"]["errorCode"] == "FUSION_NO_TARGET"
    assert resolver.calls == []
    rt.stop()


def test_dashboard_disconnect_drops_its_shared_target():
    resolver = Recorder()
    rt = runtime(resolver)
    dashboard_locks(rt)
    rt.on_client_disconnect(DASH, DASH_SESSION)

    assert terminal_says(rt, "这个水库现在什么状态")["payload"]["errorCode"] == "FUSION_NO_TARGET"
    rt.stop()


def test_clients_outside_the_terminal_pages_stay_isolated():
    resolver = Recorder()
    rt = runtime(resolver)
    dashboard_points(rt)
    dashboard_locks(rt)
    rt.client_registry.register("some-tool", "s-tool", role="")

    response = send(rt, "some-tool", "s-tool", "speech.transcript",
                    {"text": "这个水库现在什么状态", "isFinal": True}, "speech-x")

    assert response["payload"]["errorCode"] == "FUSION_NO_TARGET"
    # 存储仍按客户端/会话隔离：只读共享，不写对方
    assert rt.context_store.get_pointer(TERM, TERM_SESSION) is None
    assert rt.context_store.get_context(TERM, TERM_SESSION).locked_target is None
    rt.stop()


def test_write_actions_from_the_terminal_still_need_confirmation():
    resolver = Recorder({"intent": "flood", "actionName": "flood.runAnalysis",
                         "arguments": {}, "confidence": 0.99})
    rt = runtime(resolver)
    dashboard_locks(rt)

    response = terminal_says(rt, "对这个水库做洪水分析")

    assert response["type"] == "confirmation.request"
    assert response["payload"]["actionName"] == "flood.runAnalysis"
    rt.stop()


def test_demo_note_is_not_duplicated_when_the_llm_already_said_it():
    resolver = Recorder({"intent": "q", "actionName": "", "confidence": 0.9,
                         "chatReply": "薛峰水库（演示数据）水位912.98 m。", "speech": "演示数据：水位912.98米。"})
    rt = runtime(resolver)
    dashboard_locks(rt)
    response = terminal_says(rt, "这个水库现在什么状态")
    assert response["payload"]["summary"] == "薛峰水库（演示数据）水位912.98 m。"
    assert response["payload"]["output"]["speech"] == "演示数据：水位912.98米。"
    rt.stop()


def test_prompt_carries_the_hover_card_data_and_the_demo_rule():
    class Chat:
        prompt = ""

        def chat(self, prompt, max_tokens=0):
            Chat.prompt = prompt
            return json.dumps({"intent": "q", "actionName": "", "chatReply": "演示数据：…", "confidence": 0.9})

    adapter = IntentResolverAdapter(chat_client=Chat())
    adapter.resolve("这个水库现在什么状态", {
        "resolvedTarget": {"objectId": "h8", "objectType": "reservoir", "displayName": "薛峰水库"},
        "targetCard": XUEFENG_CARD, "pageContext": {}, "allowedActions": ["ui.openPanel"]})

    assert "悬停卡片是同一份数据" in Chat.prompt
    assert "必须说明这是演示数据" in Chat.prompt
    assert '"level": 912.98' in Chat.prompt and '"inflow": 167' in Chat.prompt


def test_single_page_fusion_is_unchanged_without_linked_roles():
    store = ContextStore()
    store.update_pointer("client", {"objectId": "r", "objectType": "reservoir", "displayName": "古贤水库",
                                    "confidence": 0.9}, "s")
    store.update_pointer("other", {"objectId": "x", "objectType": "reservoir", "displayName": "薛峰水库",
                                   "confidence": 0.9}, "s2")
    result = MultimodalFusionEngine(store).fuse("client", "这个水库", "s")
    assert result.success and result.arguments["displayName"] == "古贤水库"
    assert MultimodalFusionEngine(store).fuse("nobody", "这个水库", "s3").error_code == "FUSION_NO_TARGET"
