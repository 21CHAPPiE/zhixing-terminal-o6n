"""Stage 3 (pre-roadshow) known-bug reproductions.

1. Confirmation timeout (30 s) left the UI stuck: nothing told the client, the task
   stayed CONFIRMING, a late "继续" answered with a non-terminal CONFIRMING status and
   every new utterance was refused with TASK_STATE_INVALID.
2. After a failed LLM / task the user had to reconnect: an ERROR task kept the client's
   "current task" slot, and a slow LLM call blocked the connection's heartbeat replies.
3. Control words matched as substrings ("方案是不是不对称" -> correct).
4. The metrics summary was written over the committed reports/ files.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from src.assistant_runtime import metrics as metrics_module
from src.assistant_runtime.fusion import MultimodalFusionEngine
from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.intent_resolver_adapter import IntentResolverAdapter
from src.assistant_runtime.protocol import ActionDescriptor, ErrorCode, TaskState
from src.assistant_runtime.runtime_container import RuntimeContainer
from apps.cloud_relay.local_ws_server import LocalWSServer


class FloodResolver:
    def __init__(self):
        self.fail_next = 0
        self.delay_s = 0.0

    def __call__(self, _text, _context):
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.fail_next:
            self.fail_next -= 1
            raise RuntimeError("DeepSeek request failed: Connection error.")
        return {"intent": "flood_risk_analysis", "actionName": "flood.runAnalysis",
                "arguments": {}, "confidence": 0.99}


def _runtime(timeout_s: float = 30, resolver=None) -> RuntimeContainer:
    runtime = RuntimeContainer(
        enabled=True, fusion_window_ms=60_000, confirmation_timeout_s=timeout_s,
        intent_resolver=IntentResolverAdapter(resolver=resolver or FloodResolver()),
    )
    catalog = json.loads((ROOT / "schemas/actions/catalog.json").read_text("utf-8"))
    common = json.loads((ROOT / "schemas/actions/common.schema.json").read_text("utf-8"))
    runtime.action_catalog.register_actions("business", [
        ActionDescriptor(
            name=action["name"], description=action["description"],
            inputSchema={**common["$defs"][action["inputSchema"]["$ref"].rsplit("/", 1)[-1]],
                         "$defs": common["$defs"]},
            riskLevel=action["riskLevel"],
        )
        for action in catalog["actions"]
    ])
    runtime.start()
    return runtime


def _pointer(runtime, client="business"):
    runtime.handle_new_protocol_message({
        "type": "pointer.update", "sessionId": "s",
        "payload": {"objectId": "r-1", "objectType": "reservoir", "displayName": "古贤水库",
                    "screenX": 1, "screenY": 1, "confidence": 0.95,
                    "timestamp": int(time.time() * 1000)},
    }, client)


def _say(runtime, text, request_id, client="business"):
    return runtime.handle_new_protocol_message({
        "type": "speech.transcript", "requestId": request_id, "sessionId": "s",
        "payload": {"text": text, "isFinal": True, "language": "zh"},
    }, client)


# ---------------------------------------------------------------- 1. confirmation timeout

def test_expired_confirmation_is_pushed_to_the_client_and_never_executes():
    runtime = _runtime(timeout_s=0.05)
    _pointer(runtime)
    request = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")
    assert request["type"] == "confirmation.request"
    task_id = request["payload"]["taskId"]
    assert runtime.expire_confirmations() == []          # not yet expired

    time.sleep(0.08)
    pushed = runtime.expire_confirmations()
    assert len(pushed) == 1
    assert pushed[0]["type"] == "task.error"
    assert pushed[0]["_targetClientId"] == "business"
    assert pushed[0]["payload"]["taskId"] == task_id
    assert pushed[0]["payload"]["errorCode"] == "CONFIRMATION_EXPIRED"
    assert "超时" in pushed[0]["payload"]["errorMessage"]
    assert runtime.task_manager.get_task(task_id).current_state == TaskState.ERROR
    assert not runtime.execution_gate.has_action_invoke(task_id, "flood.runAnalysis")
    assert runtime.expire_confirmations() == []          # pushed exactly once


def test_late_continue_after_timeout_gets_a_terminal_answer_not_a_stuck_status():
    runtime = _runtime(timeout_s=0.05)
    _pointer(runtime)
    task_id = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")["payload"]["taskId"]
    time.sleep(0.08)
    late = _say(runtime, "继续", "speech-2")
    # Before the fix: task.status CONFIRMING (non-terminal -> UI shows "thinking" forever).
    assert late["type"] == "task.error"
    assert late["payload"]["errorCode"] == "CONFIRMATION_EXPIRED"
    assert not runtime.execution_gate.has_action_invoke(task_id, "flood.runAnalysis")


def test_new_request_is_accepted_after_a_confirmation_timed_out():
    runtime = _runtime(timeout_s=0.05)
    _pointer(runtime)
    first = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")["payload"]["taskId"]
    time.sleep(0.08)
    _pointer(runtime)
    again = _say(runtime, "分析这里未来6小时的淹没风险", "speech-2")
    # Before the fix: TASK_STATE_INVALID "当前任务尚未结束" until reconnect.
    assert again["type"] == "confirmation.request"
    assert again["payload"]["taskId"] != first


def test_ws_server_delivers_expired_confirmations_to_the_owning_client():
    runtime = _runtime(timeout_s=0.05)
    _pointer(runtime)
    _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")
    server = LocalWSServer(auth_token="", runtime_container=runtime)
    socket = RecordingSocket()
    server._clients_by_id["business"] = socket
    time.sleep(0.08)
    asyncio.run(server._deliver_expired_confirmations())
    assert [json.loads(raw)["payload"]["errorCode"] for raw in socket.sent] == ["CONFIRMATION_EXPIRED"]
    assert "_targetClientId" not in json.loads(socket.sent[0])


# ---------------------------------------------------------------- 2. recovery after failures

def test_error_task_releases_the_client_so_the_next_utterance_works_without_reconnect():
    runtime = _runtime()
    _pointer(runtime)
    task_id = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")["payload"]["taskId"]
    runtime.task_manager.set_error(task_id, ErrorCode.ACTION_FAILED, "provider failed")
    assert runtime.task_manager.get_current_task("business", "s") is None
    _pointer(runtime)
    again = _say(runtime, "分析这里未来6小时的淹没风险", "speech-2")
    assert again["type"] == "confirmation.request"


def test_llm_failure_then_next_utterance_succeeds_on_the_same_connection():
    resolver = FloodResolver()
    resolver.fail_next = 1
    runtime = _runtime(resolver=resolver)
    _pointer(runtime)
    failed = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")
    assert failed["type"] == "task.error"
    assert failed["payload"]["errorCode"] == "INTENT_RESOLUTION_FAILED"
    assert "大模型" in failed["payload"]["errorMessage"]
    _pointer(runtime)
    assert _say(runtime, "分析这里未来6小时的淹没风险", "speech-2")["type"] == "confirmation.request"


def test_adapter_bounds_the_llm_call_time(monkeypatch):
    import apps.pc_driver.claude_chat as claude_chat

    seen = {}

    class FakeSdkClient:
        def with_options(self, **options):
            seen.update(options)
            return self

    class FakeChat:
        def __init__(self, provider="deepseek"):
            self.client = FakeSdkClient()
            self.last_error = None

        def clear_history(self):
            pass

        def chat(self, _prompt, max_tokens=0):
            return '{"actionName":"","chatReply":"你好","speech":"你好"}'

    monkeypatch.setattr(claude_chat, "ClaudeChat", FakeChat)
    IntentResolverAdapter().resolve("你好", {"allowedActions": ["ui.openPanel"]})
    # The SDK default is 600 s x 3 attempts; the voice path must fail fast instead.
    assert 0 < seen["timeout"] <= 20
    assert seen["max_retries"] <= 1


class RecordingSocket:
    def __init__(self):
        self.sent = []

    async def send(self, message):
        self.sent.append(message)


class SlowLLMSocket(RecordingSocket):
    """Delivers a final transcript, then a heartbeat, then stays open until both answers arrive."""

    def __init__(self, messages):
        super().__init__()
        self.path = "/?clientId=terminal"
        self.request_headers = {}
        self.remote_address = ("127.0.0.1", 50000)
        self._messages = list(messages)
        self.sent_at = []

    async def send(self, message):
        self.sent.append(message)
        self.sent_at.append((json.loads(message).get("type"), time.monotonic()))

    async def close(self, code=1000, reason=""):
        pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._messages:
            return self._messages.pop(0)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            types = [kind for kind, _ in self.sent_at]
            if "heartbeat.ack" in types and "task.error" in types:
                break
            await asyncio.sleep(0.01)
        raise StopAsyncIteration


def _envelope(kind, seq, payload, request_id):
    return json.dumps({"version": "1.0.0", "type": kind, "requestId": request_id,
                       "sessionId": "s", "clientId": "terminal", "seq": seq,
                       "timestamp": int(time.time() * 1000), "payload": payload})


def test_heartbeat_is_answered_while_the_llm_call_is_still_running():
    resolver = FloodResolver()
    resolver.delay_s = 0.6
    resolver.fail_next = 1
    runtime = _runtime(resolver=resolver)
    server = LocalWSServer(auth_token="", runtime_container=runtime)
    socket = SlowLLMSocket([
        _envelope("speech.transcript", 1, {"text": "今天水位多少", "isFinal": True}, "speech-1"),
        _envelope("heartbeat", 2, {}, "hb-1"),
    ])
    started = time.monotonic()
    asyncio.run(server._handler(socket))
    times = dict((kind, at - started) for kind, at in socket.sent_at)
    # Before the fix the heartbeat waited behind the LLM call (ack after ~0.6 s, after the error).
    assert times["heartbeat.ack"] < 0.3, socket.sent_at
    assert times["task.error"] >= 0.5


# ---------------------------------------------------------------- 3. control words

@pytest.mark.parametrize("text,expected", [
    ("取消", "cancel"), ("取消。", "cancel"), ("取消吧", "cancel"), ("那就取消吧！", "cancel"),
    ("停一下", "cancel"), ("停止", "cancel"),
    ("不对", "correct"), ("不对。", "correct"), ("不是这里", "correct"), ("重新选择", "correct"),
    ("撤销", "undo"), ("撤销上一步", "undo"),
    ("继续", "continue"), ("好的，继续", "continue"), ("请继续。", "continue"),
])
def test_whole_utterance_control_commands_still_work(text, expected):
    engine = MultimodalFusionEngine(ContextStore())
    result = engine.fuse("c", text)
    assert result.is_control and result.intent == expected


@pytest.mark.parametrize("text", [
    "方案是不是不对称", "为什么水位不对", "帮我查一下取消的调度计划", "撤销令是什么意思",
    "继续播放仿真", "下游会不会继续上涨", "停止供水会有什么影响", "不对，我说的是薛峰水库",
    "取消预警以后还要做什么",
])
def test_ordinary_sentences_containing_control_words_are_not_controls(text):
    engine = MultimodalFusionEngine(ContextStore())
    result = engine.fuse("c", text)
    assert not result.is_control, text
    assert result.intent == text


def test_sentence_with_control_word_reaches_the_llm_instead_of_cancelling_the_task():
    resolver = FloodResolver()
    runtime = _runtime(resolver=resolver)
    _pointer(runtime)
    pending = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")
    task_id = pending["payload"]["taskId"]
    reply = _say(runtime, "帮我查一下取消的调度计划", "speech-2")
    # Before the fix this silently cancelled the pending task.
    assert runtime.task_manager.get_task(task_id).current_state == TaskState.CONFIRMING
    assert not (reply["type"] == "task.status" and reply["payload"].get("state") == "CANCELLED")


# ---------------------------------------------------------------- 4. reports are not overwritten

def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "missing"


def test_metrics_summary_goes_to_a_new_timestamped_cache_dir(tmp_path, monkeypatch):
    committed = [ROOT / "reports/competition_metrics_summary.json",
                 ROOT / "reports/competition_metrics_summary.csv"]
    before = [_digest(path) for path in committed]
    monkeypatch.setattr(metrics_module, "DEFAULT_REPORT_ROOT", tmp_path / ".cache")
    monkeypatch.chdir(ROOT)  # the old default was the relative "reports" dir

    collector = metrics_module.MetricsCollector(log_dir=str(tmp_path / "logs"))
    collector.start_task("t1")
    collector.record_event("t1", "speech_final")
    collector.generate_summary()

    assert [_digest(path) for path in committed] == before
    written = sorted((tmp_path / ".cache").glob("competition-metrics-*/competition_metrics_summary.*"))
    assert [path.name for path in written] == ["competition_metrics_summary.csv",
                                               "competition_metrics_summary.json"]
    assert Path(collector.report_dir) == written[0].parent


def test_metrics_collector_without_summary_creates_no_report_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(metrics_module, "DEFAULT_REPORT_ROOT", tmp_path / ".cache")
    metrics_module.MetricsCollector(log_dir=str(tmp_path / "logs"))
    assert not (tmp_path / ".cache").exists()


# ---------------------------------------------------------------- 3b. "不对，……" while confirming

class RecordingResolver(FloodResolver):
    def __init__(self):
        super().__init__()
        self.texts = []

    def __call__(self, text, context):
        self.texts.append(text)
        return super().__call__(text, context)


@pytest.mark.parametrize("text,remainder", [
    ("不对，分析这里未来6小时的淹没风险", "分析这里未来6小时的淹没风险"),
    ("不是，分析这里未来6小时的淹没风险", "分析这里未来6小时的淹没风险"),
    ("不对不对，分析这里未来6小时的淹没风险", "分析这里未来6小时的淹没风险"),
    ("不对分析这里未来6小时的淹没风险", "分析这里未来6小时的淹没风险"),  # ASR often has no comma
    ("不是这里，分析这里未来6小时的淹没风险", "分析这里未来6小时的淹没风险"),
])
def test_correction_prefix_cancels_pending_confirmation_and_handles_the_rest(text, remainder):
    resolver = RecordingResolver()
    runtime = _runtime(resolver=resolver)
    _pointer(runtime)
    first = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")["payload"]["taskId"]
    _pointer(runtime)
    reply = _say(runtime, text, "speech-2")
    # Not "当前任务尚未结束": the old task is cancelled (never executed), the rest is a new request.
    assert runtime.task_manager.get_task(first).current_state == TaskState.CANCELLED
    assert not runtime.execution_gate.has_action_invoke(first, "flood.runAnalysis")
    assert reply["type"] == "confirmation.request"
    assert reply["payload"]["taskId"] != first
    assert resolver.texts[-1] == remainder


@pytest.mark.parametrize("text,state", [
    ("不对", TaskState.UNDERSTANDING), ("不对。", TaskState.UNDERSTANDING),
    ("取消", TaskState.CANCELLED), ("不是这里", TaskState.UNDERSTANDING),
])
def test_standalone_correction_and_cancel_keep_their_behaviour(text, state):
    resolver = RecordingResolver()
    runtime = _runtime(resolver=resolver)
    _pointer(runtime)
    first = _say(runtime, "分析这里未来6小时的淹没风险", "speech-1")["payload"]["taskId"]
    _say(runtime, text, "speech-2")
    assert runtime.task_manager.get_task(first).current_state == state
    assert resolver.texts == ["分析这里未来6小时的淹没风险"]  # no extra LLM call


def test_correction_prefix_without_pending_confirmation_is_an_ordinary_sentence():
    resolver = RecordingResolver()
    runtime = _runtime(resolver=resolver)
    _say(runtime, "不对，我说的是薛峰水库", "speech-1")
    assert resolver.texts == ["不对，我说的是薛峰水库"]
