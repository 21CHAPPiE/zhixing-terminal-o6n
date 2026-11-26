import pytest
from src.assistant_runtime.task_manager import TaskManager, Task
from src.assistant_runtime.protocol import TaskState
import time

def test_task_graph_normal_flow():
    tm = TaskManager()
    root_id = "task_normal"
    
    # INTENT_RESOLUTION
    task = tm.create_task("session1", "client1", "locate object")
    root_id = task.task_id
    task.resolved_intent = "locate_object"
    task.resolved_target = {"objectId": "obj1"}
    task.selected_action = "cesium.selectObject"
    tm.record_evidence(root_id, "INTENT_RESOLUTION", {"intent": "locate_object"})
    
    # CONTEXT_BINDING
    tm.record_evidence(root_id, "CONTEXT_BINDING", {"resolvedTarget": {"objectId": "obj1"}})
    
    # ACTION_EXECUTION
    tm.record_evidence(root_id, "ACTION_EXECUTION", {"actionName": "cesium.selectObject"})
    
    tm.transition(root_id, TaskState.UNDERSTANDING)
    tm.transition(root_id, TaskState.EXECUTING)
    tm.transition(root_id, TaskState.COMPLETED)
    
    graph = tm.build_task_graph(root_id)
    assert graph["rootTaskId"] == root_id
    assert graph["status"] == "COMPLETED"
    
    node_types = [n["type"] for n in graph["nodes"]]
    assert "INTENT_RESOLUTION" in node_types
    assert "CONTEXT_BINDING" in node_types
    assert "ACTION_EXECUTION" in node_types

def test_task_graph_confirmation_flow():
    tm = TaskManager()
    task = tm.create_task("session1", "client1", "do action")
    root_id = task.task_id
    from src.assistant_runtime.action_contracts import RiskLevel
    task.risk_level = RiskLevel.WRITE
    task.selected_action = "flood.showRange"
    
    # simulate high risk confirmation
    tm.transition(root_id, TaskState.UNDERSTANDING)
    tm.transition(root_id, TaskState.CONFIRMING)
    tm.record_evidence(root_id, "CONFIRMATION", {"actionName": "flood.showRange", "risk_level": "WRITE"})
    
    graph = tm.build_task_graph(root_id)
    node_types = [n["type"] for n in graph["nodes"]]
    assert "CONFIRMATION" in node_types
    assert graph["status"] == "CONFIRMING"

def test_task_graph_correction_flow():
    tm = TaskManager()
    task = tm.create_task("session1", "client1", "do action")
    root_id = task.task_id
    tm.transition(root_id, TaskState.UNDERSTANDING)
    tm.transition(root_id, TaskState.EXECUTING)
    tm.transition(root_id, TaskState.COMPLETED)
    
    # correction creates a new revision
    new_task = tm.create_revision(root_id, "user_correction")
    new_task.resolved_target = {"objectId": "obj2"}
    new_task_id = new_task.task_id
    tm.record_evidence(new_task_id, "CONTEXT_BINDING", {"resolvedTarget": {"objectId": "obj2"}})
    
    graph = tm.build_task_graph(root_id)
    assert graph["revision"] == 2
    
    # Verify nodes from both revisions
    rev1_nodes = [n for n in graph["nodes"] if n["revision"] == 1]
    rev2_nodes = [n for n in graph["nodes"] if n["revision"] == 2]
    
    assert len(rev1_nodes) > 0
    assert len(rev2_nodes) > 0

def test_task_graph_undo_flow():
    tm = TaskManager()
    task = tm.create_task("session1", "client1", "do action")
    root_id = task.task_id
    tm.record_evidence(root_id, "ACTION_EXECUTION", {"actionName": "cesium.selectObject"})
    tm.transition(root_id, TaskState.UNDERSTANDING)
    tm.transition(root_id, TaskState.EXECUTING)
    tm.transition(root_id, TaskState.COMPLETED)
    
    tm.record_undo(root_id)
    
    graph = tm.build_task_graph(root_id)
    node_types = [n["type"] for n in graph["nodes"]]
    assert "UNDO_ROLLBACK" in node_types
