"""
Assistant Runtime 测试套件

覆盖:
- 协议模型校验
- SessionManager
- ActionCatalog (白名单、Schema校验、风险策略)
- ContextStore
- MultimodalFusionEngine (指代词绑定、时间窗口)
- TaskManager (状态机、取消、纠错、撤销)
- ConfirmationManager (read/write/critical策略)
- UndoManager
- SecurityManager (token、origin、seq、timestamp)
- MetricsCollector
"""

import sys
import os
import time

# 添加项目根目录到path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import pytest
from src.assistant_runtime.protocol import (
    MessageType, RiskLevel, TaskState, ErrorCode, VALID_TASK_TRANSITIONS,
    validate_schema, make_message, MessageEnvelope,
    ActionDescriptor, ActionCatalogPayload,
)
from src.assistant_runtime.session_manager import SessionManager
from src.assistant_runtime.client_registry import ClientRegistry
from src.assistant_runtime.action_catalog import ActionCatalog
from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.fusion import MultimodalFusionEngine
from src.assistant_runtime.task_manager import TaskManager
from src.assistant_runtime.confirmation import ConfirmationManager
from src.assistant_runtime.undo import UndoManager
from src.assistant_runtime.security import SecurityManager
from src.assistant_runtime.metrics import MetricsCollector


# ── 协议测试 ──────────────────────────────────────────────

class TestProtocol:
    def test_message_envelope_creation(self):
        msg = make_message(
            msg_type=MessageType.HEARTBEAT,
            request_id="req-1",
            session_id="sess-1",
            client_id="client-1",
            seq=1,
        )
        assert msg.type == MessageType.HEARTBEAT
        assert msg.version == "1.0.0"
        assert msg.seq == 1

    def test_validate_schema_valid(self):
        schema = {
            "type": "object",
            "properties": {"areaId": {"type": "string"}, "hours": {"type": "integer", "minimum": 1, "maximum": 72}},
            "required": ["areaId", "hours"],
            "additionalProperties": False,
        }
        valid, errors = validate_schema({"areaId": "reservoir-1", "hours": 6}, schema)
        assert valid
        assert len(errors) == 0

    def test_validate_schema_missing_required(self):
        schema = {"type": "object", "properties": {"areaId": {"type": "string"}}, "required": ["areaId"]}
        valid, errors = validate_schema({}, schema)
        assert not valid
        assert "Missing required field: areaId" in errors[0]

    def test_validate_schema_wrong_type(self):
        schema = {"type": "object", "properties": {"hours": {"type": "integer"}}, "required": ["hours"]}
        valid, errors = validate_schema({"hours": "six"}, schema)
        assert not valid

    def test_validate_schema_additional_properties(self):
        schema = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "additionalProperties": False}
        valid, errors = validate_schema({"a": "x", "b": "y"}, schema)
        assert not valid
        assert any("Unexpected" in e for e in errors)

    def test_validate_schema_range(self):
        schema = {"type": "object", "properties": {"hours": {"type": "integer", "minimum": 1, "maximum": 72}}, "required": ["hours"]}
        valid, _ = validate_schema({"hours": 0}, schema)
        assert not valid
        valid, _ = validate_schema({"hours": 73}, schema)
        assert not valid
        valid, _ = validate_schema({"hours": 36}, schema)
        assert valid

    def test_task_transitions_valid(self):
        assert TaskState.UNDERSTANDING in VALID_TASK_TRANSITIONS[TaskState.LISTENING]
        assert TaskState.COMPLETED in VALID_TASK_TRANSITIONS[TaskState.EXECUTING]

    def test_task_transitions_invalid(self):
        assert TaskState.COMPLETED not in VALID_TASK_TRANSITIONS[TaskState.IDLE]
        assert TaskState.EXECUTING not in VALID_TASK_TRANSITIONS[TaskState.IDLE]


# ── SessionManager 测试 ──────────────────────────────────

class TestSessionManager:
    def test_create_session(self):
        mgr = SessionManager()
        session = mgr.create_session("client-1")
        assert session.client_id == "client-1"
        assert session.session_id.startswith("sess-")
        assert session.token.startswith("st-")

    def test_validate_token(self):
        mgr = SessionManager()
        session = mgr.create_session("client-1")
        assert mgr.validate_token(session.token) is not None
        assert mgr.validate_token("wrong-token") is None

    def test_session_isolation(self):
        mgr = SessionManager()
        s1 = mgr.create_session("client-1")
        s2 = mgr.create_session("client-2")
        assert s1.session_id != s2.session_id
        assert s1.token != s2.token
        assert mgr.validate_token(s1.token).client_id == "client-1"
        assert mgr.validate_token(s2.token).client_id == "client-2"

    def test_destroy_session(self):
        mgr = SessionManager()
        session = mgr.create_session("client-1")
        mgr.destroy_session(session.session_id)
        assert mgr.validate_token(session.token) is None


# ── ActionCatalog 测试 ───────────────────────────────────

class TestActionCatalog:
    def _make_action(self, name="flood.showRange", risk=RiskLevel.READ):
        return ActionDescriptor(name=name, description="test", inputSchema={"type": "object", "properties": {}}, riskLevel=risk)

    def test_register_and_lookup(self):
        catalog = ActionCatalog()
        catalog.register_actions("client-1", [self._make_action()])
        assert catalog.is_action_registered("client-1", "flood.showRange")
        assert not catalog.is_action_registered("client-1", "unknown.action")

    def test_invalid_action_name(self):
        catalog = ActionCatalog()
        # 不符合 namespace.actionName 格式
        actions = [ActionDescriptor(name="invalid", description="", inputSchema={}, riskLevel=RiskLevel.READ)]
        names = catalog.register_actions("client-1", actions)
        assert len(names) == 0

    def test_risk_policy_read(self):
        catalog = ActionCatalog()
        catalog.register_actions("client-1", [self._make_action(risk=RiskLevel.READ)])
        allowed, _ = catalog.check_risk_policy("client-1", "flood.showRange")
        assert allowed

    def test_risk_policy_critical_disabled(self):
        catalog = ActionCatalog()
        catalog.register_actions("client-1", [self._make_action(risk=RiskLevel.CRITICAL)])
        allowed, reason = catalog.check_risk_policy("client-1", "flood.showRange", critical_enabled=False)
        assert not allowed
        assert reason == "ACTION_FORBIDDEN"

    def test_param_validation(self):
        catalog = ActionCatalog()
        action = ActionDescriptor(
            name="flood.showRange", description="", riskLevel=RiskLevel.READ,
            inputSchema={"type": "object", "properties": {"hours": {"type": "integer", "minimum": 1, "maximum": 72}}, "required": ["hours"]},
        )
        catalog.register_actions("client-1", [action])
        valid, _ = catalog.validate_arguments("client-1", "flood.showRange", {"hours": 6})
        assert valid
        valid, errors = catalog.validate_arguments("client-1", "flood.showRange", {"hours": 100})
        assert not valid

    def test_unregistered_action_rejected(self):
        catalog = ActionCatalog()
        valid, errors = catalog.validate_arguments("client-1", "unknown.action", {})
        assert not valid


# ── ContextStore 测试 ────────────────────────────────────

class TestContextStore:
    def test_update_context(self):
        store = ContextStore()
        store.update_context("client-1", {"pageId": "main", "route": "/test"})
        ctx = store.get_context("client-1")
        assert ctx.page_id == "main"
        assert ctx.route == "/test"

    def test_update_pointer(self):
        store = ContextStore()
        store.update_pointer("client-1", {
            "objectId": "res-1", "displayName": "水库", "confidence": 0.9,
            "screenX": 100, "screenY": 200, "timestamp": int(time.time() * 1000),
        })
        ptr = store.get_pointer("client-1")
        assert ptr.object_id == "res-1"
        assert ptr.confidence == 0.9

    def test_update_speech(self):
        store = ContextStore()
        store.update_speech("client-1", {"text": "分析这里", "isFinal": True})
        speech = store.get_speech("client-1")
        assert speech.text == "分析这里"


# ── FusionEngine 测试 ────────────────────────────────────

class TestFusionEngine:
    def _setup(self):
        store = ContextStore()
        engine = MultimodalFusionEngine(store, fusion_window_ms=1500)
        return store, engine

    def test_deictic_binding(self):
        """测试"这里"绑定到最近指向对象"""
        store, engine = self._setup()
        # 先设置pointer
        store.update_pointer("client-1", {
            "objectId": "res-1", "displayName": "古贤水库", "confidence": 0.9,
            "screenX": 100, "screenY": 200, "timestamp": int(time.time() * 1000),
        })
        # 语音含指代词
        result = engine.fuse("client-1", "分析这里未来六小时的淹没风险")
        assert result.success
        assert result.resolved_target is not None
        assert result.resolved_target.object_id == "res-1"

    def test_no_pointer_no_binding(self):
        """无可靠指向对象时不绑定"""
        store, engine = self._setup()
        result = engine.fuse("client-1", "分析这里未来六小时的淹没风险")
        assert not result.success
        assert result.error_code == "FUSION_NO_TARGET"

    def test_low_confidence_no_binding(self):
        """置信度低于阈值不绑定"""
        store, engine = self._setup()
        store.update_pointer("client-1", {
            "objectId": "res-1", "displayName": "水库", "confidence": 0.3,
            "screenX": 100, "screenY": 200, "timestamp": int(time.time() * 1000),
        })
        result = engine.fuse("client-1", "分析这里")
        assert not result.success

    def test_fusion_window_expired(self):
        """超过融合时间窗口不绑定"""
        store, engine = self._setup()
        # 使用极短窗口
        engine = MultimodalFusionEngine(store, fusion_window_ms=1)
        store.update_pointer("client-1", {
            "objectId": "res-1", "displayName": "水库", "confidence": 0.9,
            "screenX": 100, "screenY": 200, "timestamp": int(time.time() * 1000),
        })
        time.sleep(0.05)  # 超过1ms窗口
        result = engine.fuse("client-1", "分析这里")
        assert not result.success
        assert result.error_code == "FUSION_WINDOW_EXPIRED"

    def test_no_deictic_word(self):
        """无指代词不需要融合"""
        store, engine = self._setup()
        result = engine.fuse("client-1", "打开监控面板")
        assert result.success
        assert result.resolved_target is None

    def test_control_command_priority(self):
        """控制命令优先于业务意图"""
        store, engine = self._setup()
        result = engine.fuse("client-1", "取消")
        assert result.is_control
        assert result.intent == "cancel"

    def test_control_correct(self):
        store, engine = self._setup()
        result = engine.fuse("client-1", "不是这里")
        assert result.is_control
        assert result.intent == "correct"

    def test_control_undo(self):
        store, engine = self._setup()
        result = engine.fuse("client-1", "撤销上一步")
        assert result.is_control
        assert result.intent == "undo"


# ── TaskManager 测试 ─────────────────────────────────────

class TestTaskManager:
    def test_create_task(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1", "test input")
        assert task.task_id.startswith("task-")
        assert task.current_state == TaskState.LISTENING

    def test_valid_transition(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        assert mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        assert task.current_state == TaskState.UNDERSTANDING

    def test_invalid_transition(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        # LISTENING → COMPLETED is invalid
        assert not mgr.transition(task.task_id, TaskState.COMPLETED)
        assert task.current_state == TaskState.LISTENING

    def test_cancel_task(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        assert mgr.cancel_task(task.task_id)
        assert task.current_state == TaskState.CANCELLED

    def test_correct_task(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        mgr.transition(task.task_id, TaskState.CONFIRMING)
        assert mgr.correct_task(task.task_id)
        assert task.current_state == TaskState.UNDERSTANDING
        assert task.resolved_target is None

    def test_complete_task(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        mgr.transition(task.task_id, TaskState.EXECUTING)
        mgr.complete_task(task.task_id)
        assert task.current_state == TaskState.COMPLETED

    def test_set_error(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        mgr.set_error(task.task_id, ErrorCode.ACTION_FAILED, "test error")
        assert task.current_state == TaskState.ERROR
        assert "ACTION_FAILED" in task.last_error

    def test_client_disconnect_cancels_pending(self):
        mgr = TaskManager()
        task = mgr.create_task("sess-1", "client-1")
        mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        mgr.transition(task.task_id, TaskState.CONFIRMING)
        mgr.remove_client("client-1")
        assert task.current_state == TaskState.CANCELLED


# ── ConfirmationManager 测试 ─────────────────────────────

class TestConfirmationManager:
    def test_read_no_confirmation(self):
        mgr = ConfirmationManager()
        assert not mgr.needs_confirmation(RiskLevel.READ)

    def test_write_needs_confirmation(self):
        mgr = ConfirmationManager()
        assert mgr.needs_confirmation(RiskLevel.WRITE)

    def test_critical_needs_confirmation(self):
        mgr = ConfirmationManager()
        assert mgr.needs_confirmation(RiskLevel.CRITICAL)

    def test_create_and_resolve(self):
        mgr = ConfirmationManager()
        rec = mgr.create_confirmation("task-1", "flood.showRange", "summary", {}, RiskLevel.WRITE)
        assert rec.task_id == "task-1"
        resolved = mgr.resolve_confirmation("task-1", True)
        assert resolved.accepted == True

    def test_confirmation_expiry(self):
        mgr = ConfirmationManager(timeout_s=0.01)
        mgr.create_confirmation("task-1", "action", "summary", {}, RiskLevel.WRITE)
        time.sleep(0.02)
        assert mgr.is_expired("task-1")


# ── UndoManager 测试 ─────────────────────────────────────

class TestUndoManager:
    def test_register_and_get_undo(self):
        mgr = UndoManager()
        token = mgr.generate_token()
        mgr.register_undo("client-1", "task-1", "flood.showRange", RiskLevel.READ, token)
        assert mgr.is_undo_available("client-1")
        record = mgr.get_undo("client-1")
        assert record.action_name == "flood.showRange"

    def test_consume_undo(self):
        mgr = UndoManager()
        mgr.register_undo("client-1", "task-1", "action", RiskLevel.READ, "token-1")
        record = mgr.consume_undo("client-1")
        assert record is not None
        assert not mgr.is_undo_available("client-1")

    def test_critical_no_undo(self):
        mgr = UndoManager()
        result = mgr.register_undo("client-1", "task-1", "action", RiskLevel.CRITICAL, "token")
        assert not result
        assert not mgr.is_undo_available("client-1")

    def test_undo_unavailable(self):
        mgr = UndoManager()
        assert not mgr.is_undo_available("client-1")


# ── SecurityManager 测试 ─────────────────────────────────

class TestSecurityManager:
    def test_token_check(self):
        sec = SecurityManager()
        assert sec.check_token(sec.session_token)
        assert not sec.check_token("wrong-token")

    def test_origin_check(self):
        sec = SecurityManager(allowed_origins={"http://localhost:8081"})
        assert sec.check_origin("http://localhost:8081")
        assert not sec.check_origin("http://evil.com")

    def test_origin_no_whitelist(self):
        sec = SecurityManager()
        assert sec.check_origin("any-origin")

    def test_timestamp_check(self):
        sec = SecurityManager(message_max_age_s=5)
        now_ms = int(time.time() * 1000)
        assert sec.check_timestamp(now_ms)
        assert not sec.check_timestamp(now_ms - 10000 * 1000)  # 10s ago

    def test_seq_check(self):
        sec = SecurityManager()
        ok, _ = sec.check_seq(5, 6)
        assert ok
        ok, reason = sec.check_seq(5, 5)
        assert not ok
        assert reason == "SEQ_DUPLICATE"
        ok, reason = sec.check_seq(5, 3)
        assert not ok
        assert reason == "SEQ_OUT_OF_ORDER"

    def test_request_id_replay(self):
        sec = SecurityManager()
        seen = set()
        assert sec.check_request_id(seen, "req-1")
        seen.add("req-1")
        assert not sec.check_request_id(seen, "req-1")

    def test_sanitize_log(self):
        sec = SecurityManager()
        sanitized = sec.sanitize_log("token=st-abc123def456ghi789jkl012mno345pqr678")
        assert "st-***" in sanitized

    def test_localhost_default(self):
        sec = SecurityManager(allow_lan=False)
        assert sec.get_bind_host() == "localhost"

    def test_lan_mode(self):
        sec = SecurityManager(allow_lan=True)
        assert sec.get_bind_host() == "0.0.0.0"


# ── MetricsCollector 测试 ────────────────────────────────

class TestMetricsCollector:
    def _make_dirs(self):
        import tempfile
        base = tempfile.mkdtemp(prefix="metrics_test_")
        return os.path.join(base, "logs"), os.path.join(base, "reports")

    def test_record_events(self):
        log_dir, report_dir = self._make_dirs()
        mgr = MetricsCollector(log_dir=log_dir, report_dir=report_dir)
        mgr.start_task("task-1")
        mgr.record_event("task-1", "gesture_received")
        time.sleep(0.01)
        mgr.record_event("task-1", "action_completed", {"success": True})
        summary = mgr.generate_summary()
        assert summary["total_tasks"] == 1
        assert summary["success_count"] == 1

    def test_action_invocation_count(self):
        log_dir, report_dir = self._make_dirs()
        mgr = MetricsCollector(log_dir=log_dir, report_dir=report_dir)
        mgr.record_action_invocation("flood.showRange")
        mgr.record_action_invocation("flood.showRange")
        summary = mgr.generate_summary()
        assert summary["action_invocations"]["flood.showRange"] == 2

    def test_metrics_files_created(self):
        log_dir, report_dir = self._make_dirs()
        mgr = MetricsCollector(log_dir=log_dir, report_dir=report_dir)
        mgr.start_task("task-1")
        mgr.record_event("task-1", "gesture_received")
        mgr.generate_summary()
        assert os.path.exists(os.path.join(log_dir, "competition_metrics.jsonl"))
        assert os.path.exists(os.path.join(report_dir, "competition_metrics_summary.json"))


# ── 客户端隔离测试 ───────────────────────────────────────

class TestClientIsolation:
    def test_two_clients_separate_actions(self):
        catalog = ActionCatalog()
        catalog.register_actions("client-1", [
            ActionDescriptor(name="flood.showRange", description="", inputSchema={}, riskLevel=RiskLevel.READ)
        ])
        catalog.register_actions("client-2", [
            ActionDescriptor(name="table.filter", description="", inputSchema={}, riskLevel=RiskLevel.READ)
        ])
        assert catalog.is_action_registered("client-1", "flood.showRange")
        assert not catalog.is_action_registered("client-2", "flood.showRange")
        assert catalog.is_action_registered("client-2", "table.filter")

    def test_two_clients_separate_context(self):
        store = ContextStore()
        store.update_context("client-1", {"pageId": "cesium"})
        store.update_context("client-2", {"pageId": "table"})
        assert store.get_context("client-1").page_id == "cesium"
        assert store.get_context("client-2").page_id == "table"

    def test_two_clients_separate_sessions(self):
        mgr = SessionManager()
        s1 = mgr.create_session("client-1")
        s2 = mgr.create_session("client-2")
        assert s1.session_id != s2.session_id
