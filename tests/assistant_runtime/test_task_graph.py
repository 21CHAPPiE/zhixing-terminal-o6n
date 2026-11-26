"""
Round 1 TaskGraph 单元测试
- to_dict() 修复验证
- get_children / get_subtree / create_subtask 任务树遍历
- build_task_graph 动态 DAG 生成
- CONFIRMING 节点仅在 WRITE/CRITICAL risk 下出现
- 状态观察器扩展验证
"""

import json
import time
import pytest

from src.assistant_runtime.task_manager import TaskManager, Task, _find_step_ts
from src.assistant_runtime.protocol import TaskState, RiskLevel, ErrorCode


# ── helpers ────────────────────────────────────────────────

def make_tm() -> TaskManager:
    return TaskManager()


def create_basic_task(tm: TaskManager, user_input: str = "查看水库") -> Task:
    return tm.create_task("session-1", "client-1", user_input)


def advance_to_completed(tm: TaskManager, task: Task,
                         action: str = "cesium.selectObject",
                         risk: RiskLevel = RiskLevel.READ,
                         with_confirming: bool = False):
    """推进任务从 LISTENING 到 COMPLETED"""
    task.resolved_intent = "select"
    task.selected_action = action
    task.risk_level = risk
    tm.transition(task.task_id, TaskState.UNDERSTANDING)
    if with_confirming:
        tm.transition(task.task_id, TaskState.CONFIRMING)
    tm.transition(task.task_id, TaskState.EXECUTING)
    tm.complete_task(task.task_id)


# ── to_dict() 修复验证 ──────────────────────────────────────

class TestToDictFix:
    def test_execution_steps_present_in_dict(self):
        """修复前 to_dict() 不含 executionSteps，修复后必须包含。"""
        tm = make_tm()
        task = create_basic_task(tm)
        d = task.to_dict()
        assert "executionSteps" in d, "to_dict() must export executionSteps"
        assert isinstance(d["executionSteps"], list)

    def test_execution_steps_not_empty_after_transitions(self):
        tm = make_tm()
        task = create_basic_task(tm)
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        d = task.to_dict()
        assert len(d["executionSteps"]) >= 1
        assert d["executionSteps"][0]["to"] == "UNDERSTANDING"

    def test_undo_token_present_in_dict(self):
        """修复前 to_dict() 不含 undoToken，修复后必须包含。"""
        tm = make_tm()
        task = create_basic_task(tm)
        tm.set_undo_token(task.task_id, "undo-abc")
        d = task.to_dict()
        assert "undoToken" in d
        assert d["undoToken"] == "undo-abc"
        assert d["undoAvailable"] is True

    def test_execution_steps_copy_is_independent(self):
        """to_dict() 返回的 executionSteps 应是独立拷贝。"""
        tm = make_tm()
        task = create_basic_task(tm)
        d1 = task.to_dict()
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        d2 = task.to_dict()
        assert len(d1["executionSteps"]) < len(d2["executionSteps"])

    def test_full_lifecycle_steps(self):
        """完整生命周期的 execution_steps 记录。"""
        tm = make_tm()
        task = create_basic_task(tm, "分析大坝")
        task.selected_action = "flood.runAnalysis"
        task.risk_level = RiskLevel.WRITE
        task.resolved_intent = "analyze"

        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.CONFIRMING)
        tm.transition(task.task_id, TaskState.EXECUTING)
        tm.complete_task(task.task_id)

        d = task.to_dict()
        steps = d["executionSteps"]
        transitions = [s["to"] for s in steps if "to" in s]
        assert transitions == [
            "UNDERSTANDING", "CONFIRMING", "EXECUTING", "COMPLETED"
        ]


# ── get_children / get_subtree 任务树遍历 ──────────────────

class TestTaskTreeTraversal:
    def test_get_children_empty(self):
        tm = make_tm()
        task = create_basic_task(tm)
        children = tm.get_children(task.task_id)
        assert children == []

    def test_get_children_with_subtask(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        sub = tm.create_subtask(parent.task_id, "子任务 A")
        children = tm.get_children(parent.task_id)
        assert len(children) == 1
        assert children[0].task_id == sub.task_id

    def test_get_children_multiple(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        sub_a = tm.create_subtask(parent.task_id, "子任务 A")
        sub_b = tm.create_subtask(parent.task_id, "子任务 B")
        children = tm.get_children(parent.task_id)
        assert len(children) == 2
        assert {c.task_id for c in children} == {sub_a.task_id, sub_b.task_id}

    def test_get_subtree_single_task(self):
        tm = make_tm()
        task = create_basic_task(tm)
        tree = tm.get_subtree(task.task_id)
        assert len(tree) == 1
        assert tree[0].task_id == task.task_id

    def test_get_subtree_with_subtasks_and_revision(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        sub = tm.create_subtask(parent.task_id, "子任务")

        # 完成 parent 后创建 revision
        advance_to_completed(tm, parent)
        rev = tm.create_revision(parent.task_id)

        tree = tm.get_subtree(parent.root_task_id)
        assert len(tree) == 3
        task_ids = {t.task_id for t in tree}
        assert parent.task_id in task_ids
        assert sub.task_id in task_ids
        assert rev.task_id in task_ids

    def test_get_subtree_sorted_by_created_at(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        time.sleep(0.001)
        sub = tm.create_subtask(parent.task_id, "子任务")

        tree = tm.get_subtree(parent.root_task_id)
        assert tree[0].task_id == parent.task_id
        assert tree[1].task_id == sub.task_id

    def test_get_subtree_nonexistent(self):
        tm = make_tm()
        tree = tm.get_subtree("nonexistent-id")
        assert tree == []


# ── create_subtask ────────────────────────────────────────

class TestCreateSubtask:
    def test_subtask_inherits_root_fields(self):
        tm = make_tm()
        parent = create_basic_task(tm, "查看水库")
        sub = tm.create_subtask(parent.task_id, "定位对象")
        assert sub is not None
        assert sub.root_task_id == parent.root_task_id
        assert sub.parent_task_id == parent.task_id
        assert sub.conversation_id == parent.conversation_id
        assert sub.client_id == parent.client_id
        assert sub.session_id == parent.session_id

    def test_subtask_same_revision(self):
        """子任务 revision 不递增（区别于 create_revision）。"""
        tm = make_tm()
        parent = create_basic_task(tm)
        sub = tm.create_subtask(parent.task_id)
        assert sub.revision == parent.revision

    def test_subtask_with_selected_action(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        sub = tm.create_subtask(parent.task_id, selected_action="flood.showRange")
        assert sub.selected_action == "flood.showRange"

    def test_subtask_nonexistent_parent(self):
        tm = make_tm()
        result = tm.create_subtask("nonexistent-id")
        assert result is None

    def test_subtask_appears_in_children_index(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        sub = tm.create_subtask(parent.task_id)
        assert sub.task_id in tm._children_index.get(parent.task_id, [])

    def test_revision_appears_in_children_index(self):
        tm = make_tm()
        parent = create_basic_task(tm)
        advance_to_completed(tm, parent)
        rev = tm.create_revision(parent.task_id)
        assert rev.task_id in tm._children_index.get(parent.task_id, [])
        assert rev.revision == parent.revision + 1


# ── build_task_graph DAG 生成 ────────────────────────────

class TestBuildTaskGraph:
    def test_graph_basic_structure(self):
        tm = make_tm()
        task = create_basic_task(tm, "查看水库")
        advance_to_completed(tm, task, "cesium.selectObject", RiskLevel.READ)

        graph = tm.build_task_graph(task.root_task_id)
        assert graph is not None
        assert graph["rootTaskId"] == task.root_task_id
        assert graph["status"] == "COMPLETED"
        assert isinstance(graph["nodes"], list)
        assert isinstance(graph["edges"], list)
        assert isinstance(graph["evidence"], list)
        assert graph["evidence"] == []  # Round 2 才填充
        assert graph["context"]["userInput"] == "查看水库"

    def test_graph_nonexistent_root(self):
        tm = make_tm()
        assert tm.build_task_graph("nonexistent") is None

    def test_graph_nodes_for_read_task_no_confirmation(self):
        """低风险 READ 任务不应产生 CONFIRMATION 节点。"""
        tm = make_tm()
        task = create_basic_task(tm, "查看水库")
        task.resolved_intent = "select"
        task.selected_action = "cesium.selectObject"
        task.risk_level = RiskLevel.READ
        task.resolved_target = {"objectId": "gate-a", "objectType": "reservoir", "displayName": "Gate-A"}

        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.EXECUTING)
        tm.complete_task(task.task_id)

        graph = tm.build_task_graph(task.root_task_id)
        node_types = [n["type"] for n in graph["nodes"]]
        assert "CONFIRMATION" not in node_types, \
            "READ 任务不应产生 CONFIRMATION 节点"
        assert "USER_INPUT" in node_types
        assert "INTENT_RESOLUTION" in node_types
        assert "CONTEXT_BINDING" in node_types  # 有 resolved_target
        assert "ACTION_EXECUTION" in node_types
        assert "STATUS_FEEDBACK" in node_types

    def test_graph_nodes_for_write_task_with_confirmation(self):
        """WRITE 风险的任务经过 CONFIRMING 时必须产生 CONFIRMATION 节点。"""
        tm = make_tm()
        task = create_basic_task(tm, "分析大坝淹没范围")
        task.resolved_intent = "analyze"
        task.selected_action = "flood.runAnalysis"
        task.risk_level = RiskLevel.WRITE

        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.CONFIRMING)
        tm.transition(task.task_id, TaskState.EXECUTING)
        tm.complete_task(task.task_id)

        graph = tm.build_task_graph(task.root_task_id)
        node_types = [n["type"] for n in graph["nodes"]]
        assert "CONFIRMATION" in node_types, \
            "WRITE 任务经过 CONFIRMING 时必须产生 CONFIRMATION 节点"

    def test_graph_edges_sequential(self):
        """DAG 边应该连接相邻节点形成序列。"""
        tm = make_tm()
        task = create_basic_task(tm, "查看水库")
        advance_to_completed(tm, task, "cesium.selectObject", RiskLevel.READ)

        graph = tm.build_task_graph(task.root_task_id)
        edges = graph["edges"]
        assert all("source" in e and "target" in e for e in edges)
        # 检查首尾连接
        sources = {e["source"] for e in edges}
        targets = {e["target"] for e in edges}
        assert f"{task.task_id}:input" in sources
        assert f"{task.task_id}:status_feedback" in targets

    def test_graph_with_subtask_cross_edges(self):
        tm = make_tm()
        parent = create_basic_task(tm, "主任务")
        sub = tm.create_subtask(parent.task_id, "子任务")

        graph = tm.build_task_graph(parent.root_task_id)
        cross_edges = [e for e in graph["edges"] if e["type"] == "subtask"]
        assert len(cross_edges) == 1
        assert cross_edges[0]["source"] == f"{parent.task_id}:status_feedback"
        assert cross_edges[0]["target"] == f"{sub.task_id}:input"

    def test_graph_with_revision_cross_edges(self):
        tm = make_tm()
        parent = create_basic_task(tm, "查看 Gate-A")
        advance_to_completed(tm, parent)
        rev = tm.create_revision(parent.task_id)

        graph = tm.build_task_graph(parent.root_task_id)
        rev_edges = [e for e in graph["edges"] if e["type"] == "revision"]
        assert len(rev_edges) == 1
        assert "revision 2" in rev_edges[0]["label"]

    def test_graph_cancelled_task(self):
        tm = make_tm()
        task = create_basic_task(tm, "取消这个")
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.cancel_task(task.task_id)

        graph = tm.build_task_graph(task.root_task_id)
        assert graph["status"] == "CANCELLED"
        feedback = next(n for n in graph["nodes"] if n["type"] == "STATUS_FEEDBACK")
        assert feedback["status"] == "CANCELLED"

    def test_graph_error_task(self):
        tm = make_tm()
        task = create_basic_task(tm, "失败任务")
        task.selected_action = "flood.runAnalysis"
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.EXECUTING)
        tm.set_error(task.task_id, ErrorCode.ACTION_FAILED, "真实服务不可达")

        graph = tm.build_task_graph(task.root_task_id)
        assert graph["status"] == "ERROR"
        exec_node = next(n for n in graph["nodes"] if n["type"] == "ACTION_EXECUTION")
        assert exec_node["error"] == "ACTION_FAILED: 真实服务不可达"

    def test_graph_executing_status(self):
        """正在执行中的任务应返回 EXECUTING 状态。"""
        tm = make_tm()
        task = create_basic_task(tm, "执行中")
        task.selected_action = "cesium.selectObject"
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.EXECUTING)

        graph = tm.build_task_graph(task.root_task_id)
        assert graph["status"] == "EXECUTING"


# ── 状态观察器扩展验证 ────────────────────────────────────

class TestStateObserverEnhanced:
    def test_observer_receives_enriched_data(self):
        events = []
        tm = make_tm()
        tm.set_state_observer(events.append)

        task = create_basic_task(tm, "查看水库")
        task.selected_action = "cesium.selectObject"
        task.risk_level = RiskLevel.READ

        tm.transition(task.task_id, TaskState.UNDERSTANDING)

        # 至少两个事件：create（IDLE→LISTENING）和 transition（LISTENING→UNDERSTANDING）
        assert len(events) >= 2
        latest = events[-1]
        assert "root_task_id" in latest
        assert "parent_task_id" in latest
        assert "revision" in latest
        assert "selected_action" in latest
        assert "risk_level" in latest
        assert latest["state"] == "UNDERSTANDING"

    def test_observer_called_on_cancel(self):
        events = []
        tm = make_tm()
        tm.set_state_observer(events.append)

        task = create_basic_task(tm, "待取消")
        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.cancel_task(task.task_id)

        cancel_events = [e for e in events if e["state"] == "CANCELLED"]
        assert len(cancel_events) == 1


# ── _find_step_ts 辅助函数 ────────────────────────────────

class TestFindStepTs:
    def test_finds_existing_state(self):
        steps = [
            {"from": "LISTENING", "to": "UNDERSTANDING", "timestamp": 100.0},
            {"from": "UNDERSTANDING", "to": "EXECUTING", "timestamp": 200.0},
        ]
        assert _find_step_ts(steps, "UNDERSTANDING") == 100.0
        assert _find_step_ts(steps, "EXECUTING") == 200.0

    def test_returns_none_for_missing_state(self):
        steps = [{"from": "LISTENING", "to": "UNDERSTANDING", "timestamp": 100.0}]
        assert _find_step_ts(steps, "CONFIRMING") is None

    def test_returns_none_for_empty_steps(self):
        assert _find_step_ts([], "UNDERSTANDING") is None


# ── 真实 JSON 输出验证 ────────────────────────────────────

class TestGraphJsonOutput:
    def test_complete_graph_is_json_serializable(self):
        """确保 build_task_graph 输出可被 json.dumps 序列化。"""
        tm = make_tm()
        task = create_basic_task(tm, "分析大坝")
        task.resolved_intent = "analyze"
        task.selected_action = "flood.runAnalysis"
        task.risk_level = RiskLevel.WRITE
        task.resolved_target = {"objectId": "dam-1", "objectType": "dam", "displayName": "大坝A"}

        tm.transition(task.task_id, TaskState.UNDERSTANDING)
        tm.transition(task.task_id, TaskState.CONFIRMING)
        tm.transition(task.task_id, TaskState.EXECUTING)
        tm.complete_task(task.task_id)

        graph = tm.build_task_graph(task.root_task_id)
        json_str = json.dumps(graph, ensure_ascii=False, indent=2)
        assert isinstance(json_str, str)
        parsed = json.loads(json_str)
        assert parsed["rootTaskId"] == task.root_task_id
        assert len(parsed["nodes"]) >= 5  # input + intent + context + confirm + exec + feedback
