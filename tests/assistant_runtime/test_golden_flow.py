"""
黄金流程自动化测试

模拟完整比赛演示流程：
1. 手势指向 → 2. 语音"分析这里" → 3. 融合绑定 → 4. 确认 → 5. 执行
6. 纠错 → 7. 重新选择 → 8. 撤销

不依赖真实Rock5A、摄像头或外部大模型。
"""

import sys
import os
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import pytest
from src.assistant_runtime.context_store import ContextStore
from src.assistant_runtime.fusion import MultimodalFusionEngine
from src.assistant_runtime.task_manager import TaskManager
from src.assistant_runtime.confirmation import ConfirmationManager
from src.assistant_runtime.undo import UndoManager
from src.assistant_runtime.action_catalog import ActionCatalog
from src.assistant_runtime.session_manager import SessionManager
from src.assistant_runtime.security import SecurityManager
from src.assistant_runtime.metrics import MetricsCollector
from src.assistant_runtime.protocol import RiskLevel, TaskState, ErrorCode, ActionDescriptor


class TestGoldenFlow:
    """比赛黄金任务完整流程测试"""

    def setup_method(self):
        """初始化所有模块"""
        self.session_mgr = SessionManager()
        self.action_catalog = ActionCatalog()
        self.context_store = ContextStore()
        self.fusion_engine = MultimodalFusionEngine(self.context_store, fusion_window_ms=1500)
        self.task_mgr = TaskManager()
        self.confirmation_mgr = ConfirmationManager()
        self.undo_mgr = UndoManager()
        self.security = SecurityManager()
        self.metrics = MetricsCollector()

        self.client_id = "test-client"
        self.session = self.session_mgr.create_session(self.client_id)

        # 注册动作
        self.action_catalog.register_actions(self.client_id, [
            ActionDescriptor(
                name="flood.showRange",
                description="显示淹没范围",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "areaId": {"type": "string"},
                        "hours": {"type": "integer", "minimum": 1, "maximum": 72},
                    },
                    "required": ["areaId", "hours"],
                    "additionalProperties": False,
                },
                riskLevel=RiskLevel.READ,
            ),
            ActionDescriptor(
                name="cesium.selectObject",
                description="选中对象",
                inputSchema={
                    "type": "object",
                    "properties": {"objectId": {"type": "string"}},
                    "required": ["objectId"],
                    "additionalProperties": False,
                },
                riskLevel=RiskLevel.READ,
            ),
        ])

    def test_full_golden_flow(self):
        """完整黄金流程：指向→语音→融合→执行→撤销"""
        # Step 1: 手势指向水库
        self.context_store.update_pointer(self.client_id, {
            "objectId": "reservoir-guxian",
            "objectType": "reservoir",
            "displayName": "古贤水库",
            "confidence": 0.92,
            "screenX": 640,
            "screenY": 360,
            "timestamp": int(time.time() * 1000),
        })
        pointer = self.context_store.get_pointer(self.client_id)
        assert pointer.object_id == "reservoir-guxian"

        # Step 2: 语音"分析这里未来六小时的淹没风险"
        speech_text = "分析这里未来六小时的淹没风险"
        self.context_store.update_speech(self.client_id, {"text": speech_text, "isFinal": True})

        # Step 3: 融合
        result = self.fusion_engine.fuse(self.client_id, speech_text)
        assert result.success
        assert result.resolved_target is not None
        assert result.resolved_target.object_id == "reservoir-guxian"
        assert result.resolved_target.display_name == "古贤水库"

        # Step 4: 创建任务
        task = self.task_mgr.create_task(
            self.session.session_id, self.client_id, speech_text
        )
        self.metrics.start_task(task.task_id)
        self.metrics.record_event(task.task_id, "gesture_received")
        self.metrics.record_event(task.task_id, "speech_received")
        self.metrics.record_event(task.task_id, "intent_resolved")

        # Step 5: 映射到动作
        action_name = "flood.showRange"
        arguments = {"areaId": result.resolved_target.object_id, "hours": 6}

        # 参数校验
        valid, errors = self.action_catalog.validate_arguments(self.client_id, action_name, arguments)
        assert valid

        # 风险检查
        allowed, _ = self.action_catalog.check_risk_policy(self.client_id, action_name)
        assert allowed

        # read动作直接执行
        task.selected_action = action_name
        task.arguments = arguments
        task.risk_level = RiskLevel.READ

        # 模拟执行
        self.task_mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        self.task_mgr.transition(task.task_id, TaskState.EXECUTING)
        self.metrics.record_event(task.task_id, "action_sent")
        self.metrics.record_event(task.task_id, "action_completed", {"success": True})

        # 注册undo
        undo_token = self.undo_mgr.generate_token()
        self.undo_mgr.register_undo(
            self.client_id, task.task_id, action_name, RiskLevel.READ, undo_token
        )
        assert self.undo_mgr.is_undo_available(self.client_id)

        # 完成
        self.task_mgr.complete_task(task.task_id)
        assert task.current_state == TaskState.COMPLETED

        # Step 6: 撤销
        undo_record = self.undo_mgr.consume_undo(self.client_id)
        assert undo_record is not None
        assert undo_record.action_name == "flood.showRange"

        # 指标验证
        summary = self.metrics.generate_summary()
        assert summary["total_tasks"] == 1
        assert summary["success_count"] == 1

    def test_correction_flow(self):
        """纠错流程：指向→语音→纠错→重新选择"""
        # 初始指向
        self.context_store.update_pointer(self.client_id, {
            "objectId": "wrong-area",
            "objectType": "reservoir",
            "displayName": "错误区域",
            "confidence": 0.9,
            "screenX": 100, "screenY": 100,
            "timestamp": int(time.time() * 1000),
        })

        # 语音
        result = self.fusion_engine.fuse(self.client_id, "分析这里的淹没风险")
        assert result.success

        # 创建任务
        task = self.task_mgr.create_task(self.session.session_id, self.client_id, "分析这里")
        self.task_mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        self.task_mgr.transition(task.task_id, TaskState.CONFIRMING)

        # 用户说"不是这里"
        correct_result = self.fusion_engine.fuse(self.client_id, "不是这里")
        assert correct_result.is_control
        assert correct_result.intent == "correct"

        # 纠错
        assert self.task_mgr.correct_task(task.task_id)
        assert task.current_state == TaskState.UNDERSTANDING
        assert task.resolved_target is None

        # 重新指向正确区域
        self.context_store.update_pointer(self.client_id, {
            "objectId": "correct-area",
            "objectType": "reservoir",
            "displayName": "正确区域",
            "confidence": 0.95,
            "screenX": 200, "screenY": 200,
            "timestamp": int(time.time() * 1000),
        })

        # 重新融合
        result2 = self.fusion_engine.fuse(self.client_id, "分析这里的淹没风险")
        assert result2.success
        assert result2.resolved_target.object_id == "correct-area"

    def test_cancel_flow(self):
        """取消流程"""
        task = self.task_mgr.create_task(self.session.session_id, self.client_id, "test")
        self.task_mgr.transition(task.task_id, TaskState.UNDERSTANDING)

        cancel_result = self.fusion_engine.fuse(self.client_id, "取消")
        assert cancel_result.is_control
        assert cancel_result.intent == "cancel"

        assert self.task_mgr.cancel_task(task.task_id)
        assert task.current_state == TaskState.CANCELLED

    def test_write_action_requires_confirmation(self):
        """write动作必须确认"""
        self.action_catalog.register_actions(self.client_id, [
            ActionDescriptor(
                name="data.delete",
                description="删除数据",
                inputSchema={"type": "object", "properties": {}, "required": []},
                riskLevel=RiskLevel.WRITE,
            ),
        ])
        assert self.confirmation_mgr.needs_confirmation(RiskLevel.WRITE)

    def test_critical_action_blocked(self):
        """critical动作默认禁用"""
        self.action_catalog.register_actions(self.client_id, [
            ActionDescriptor(
                name="system.shutdown",
                description="关闭系统",
                inputSchema={"type": "object", "properties": {}, "required": []},
                riskLevel=RiskLevel.CRITICAL,
            ),
        ])
        allowed, reason = self.action_catalog.check_risk_policy(
            self.client_id, "system.shutdown", critical_enabled=False
        )
        assert not allowed
        assert reason == "ACTION_FORBIDDEN"

    def test_unregistered_action_rejected(self):
        """未注册动作被拒绝"""
        valid, errors = self.action_catalog.validate_arguments(
            self.client_id, "unknown.action", {}
        )
        assert not valid

    def test_param_schema_error(self):
        """参数Schema错误"""
        valid, errors = self.action_catalog.validate_arguments(
            self.client_id, "flood.showRange", {"areaId": "res-1", "hours": "not-a-number"}
        )
        assert not valid

    def test_disconnect_cancels_pending_write(self):
        """断线后不自动继续待确认的write动作"""
        task = self.task_mgr.create_task(self.session.session_id, self.client_id, "write task")
        self.task_mgr.transition(task.task_id, TaskState.UNDERSTANDING)
        self.task_mgr.transition(task.task_id, TaskState.CONFIRMING)
        # 模拟断线
        self.task_mgr.remove_client(self.client_id)
        assert task.current_state == TaskState.CANCELLED
