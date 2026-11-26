"""
TaskManager - 统一任务状态机

管理任务生命周期：IDLE → LISTENING → UNDERSTANDING → CONFIRMING → EXECUTING → COMPLETED
支持取消、纠错、撤销、超时和错误处理。

TaskGraph 能力（Round 1）：
- get_children / get_subtree / create_subtask — 任务树遍历与并行子任务
- build_task_graph — 从真实 Task 状态动态生成 DAG 节点与边
"""

from __future__ import annotations

import time
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .protocol import TaskState, RiskLevel, VALID_TASK_TRANSITIONS, ErrorCode

logger = logging.getLogger(__name__)


@dataclass
class Task:
    """单个任务"""
    task_id: str
    session_id: str
    client_id: str
    conversation_id: str = ""
    root_task_id: str = ""
    parent_task_id: Optional[str] = None
    revision: int = 1
    user_input: str = ""
    resolved_intent: str = ""
    resolved_target: Optional[Dict[str, Any]] = None
    selected_action: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    risk_level: RiskLevel = RiskLevel.READ
    current_state: TaskState = TaskState.IDLE
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    execution_steps: List[Dict[str, Any]] = field(default_factory=list)
    last_error: Optional[str] = None
    undo_available: bool = False
    undo_token: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "taskId": self.task_id,
            "sessionId": self.session_id,
            "clientId": self.client_id,
            "conversationId": self.conversation_id,
            "rootTaskId": self.root_task_id,
            "parentTaskId": self.parent_task_id,
            "revision": self.revision,
            "userInput": self.user_input,
            "resolvedIntent": self.resolved_intent,
            "resolvedTarget": self.resolved_target,
            "selectedAction": self.selected_action,
            "arguments": self.arguments,
            "riskLevel": self.risk_level.value,
            "currentState": self.current_state.value,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "executionSteps": list(self.execution_steps),
            "undoAvailable": self.undo_available,
            "undoToken": self.undo_token,
            "lastError": self.last_error,
        }


class TaskManager:
    """统一任务管理器

    唯一事实源：所有 Task 状态由此管理器持有和变更。
    TaskGraph 生成通过 build_task_graph() 从真实 Task 数据派生，不引入独立存储。
    """

    def __init__(self):
        self._tasks: Dict[str, Task] = {}  # task_id -> Task
        self._client_tasks: Dict[str, str] = {}  # client/session key -> current task_id
        self._state_observer: Optional[Callable[[dict], None]] = None
        # 辅助索引：parent_task_id -> [child task_ids]
        self._children_index: Dict[str, List[str]] = {}

    def set_state_observer(self, observer: Optional[Callable[[dict], None]]) -> None:
        """Register a read-only lifecycle observer; task ownership remains here."""
        self._state_observer = observer

    def _notify_state(self, task: Task, previous: Optional[TaskState] = None) -> None:
        if self._state_observer is None:
            return
        try:
            self._state_observer({
                "task_id": task.task_id,
                "root_task_id": task.root_task_id,
                "parent_task_id": task.parent_task_id,
                "revision": task.revision,
                "state": task.current_state.value,
                "previous_state": previous.value if previous else None,
                "selected_action": task.selected_action,
                "risk_level": task.risk_level.value,
                "timestamp_monotonic": time.monotonic(),
            })
        except Exception as exc:
            logger.debug("Task state observer failed: %s", exc)

    def create_task(
        self,
        session_id: str,
        client_id: str,
        user_input: str = "",
        *,
        conversation_id: str = "",
        root_task_id: str = "",
        parent_task_id: Optional[str] = None,
        revision: int = 1,
    ) -> Task:
        """创建新任务"""
        task_id = f"task-{secrets.token_hex(8)}"
        resolved_conversation_id = conversation_id or f"conversation-{secrets.token_hex(8)}"
        task = Task(
            task_id=task_id,
            session_id=session_id,
            client_id=client_id,
            conversation_id=resolved_conversation_id,
            root_task_id=root_task_id or task_id,
            parent_task_id=parent_task_id,
            revision=max(1, int(revision)),
            user_input=user_input,
            current_state=TaskState.LISTENING,
        )
        self._tasks[task_id] = task
        self._client_tasks[self._client_key(client_id, session_id)] = task_id
        # 维护子任务索引
        if parent_task_id:
            self._children_index.setdefault(parent_task_id, []).append(task_id)
        logger.info(f"Task created: {task_id} for client {client_id}")
        self._notify_state(task, TaskState.IDLE)
        return task

    def create_revision(self, parent_task_id: str, session_id: str = "") -> Optional[Task]:
        """Create a new immutable execution revision from a completed task."""
        parent = self._tasks.get(parent_task_id)
        if not parent or parent.current_state != TaskState.COMPLETED:
            return None
        return self.create_task(
            session_id or parent.session_id,
            parent.client_id,
            parent.user_input,
            conversation_id=parent.conversation_id,
            root_task_id=parent.root_task_id,
            parent_task_id=parent.task_id,
            revision=parent.revision + 1,
        )

    def get_task(self, task_id: str) -> Optional[Task]:
        return self._tasks.get(task_id)

    @staticmethod
    def _client_key(client_id: str, session_id: str = "") -> str:
        return f"{client_id}\x1f{session_id}" if session_id else client_id

    def get_current_task(self, client_id: str, session_id: str = "") -> Optional[Task]:
        """获取客户端当前任务"""
        task_id = self._client_tasks.get(self._client_key(client_id, session_id))
        if not task_id and not session_id:
            prefix = f"{client_id}\x1f"
            task_id = next(
                (value for key, value in reversed(list(self._client_tasks.items()))
                 if key.startswith(prefix)),
                None,
            )
        if task_id:
            return self._tasks.get(task_id)
        return None

    def get_latest_task(
        self,
        client_id: str,
        session_id: str = "",
        conversation_id: str = "",
    ) -> Optional[Task]:
        """Return the latest revision without making a terminal task active again."""
        candidates = [
            task for task in self._tasks.values()
            if task.client_id == client_id
            and (not session_id or task.session_id == session_id)
            and (not conversation_id or task.conversation_id == conversation_id)
        ]
        if not candidates and conversation_id:
            candidates = [
                task for task in self._tasks.values()
                if task.client_id == client_id and task.conversation_id == conversation_id
            ]
        return max(candidates, key=lambda task: (task.revision, task.created_at), default=None)

    def transition(self, task_id: str, target_state: TaskState) -> bool:
        """状态转换，只允许合法转换"""
        task = self._tasks.get(task_id)
        if not task:
            logger.warning(f"Task not found: {task_id}")
            return False

        allowed = VALID_TASK_TRANSITIONS.get(task.current_state, [])
        if target_state not in allowed:
            logger.warning(
                f"Invalid task transition: {task.current_state} → {target_state} "
                f"(task={task_id})"
            )
            return False

        previous = task.current_state
        task.current_state = target_state
        task.updated_at = time.time()
        task.execution_steps.append({
            "from": previous.value,
            "to": target_state.value,
            "timestamp": task.updated_at,
        })
        self._notify_state(task, previous)
        logger.info(f"Task {task_id}: {previous.value} → {target_state.value}")
        return True

    def cancel_task(self, task_id: str, reason: str = "user_cancelled") -> bool:
        """取消任务"""
        task = self._tasks.get(task_id)
        if not task:
            return False
        # 从任何活跃状态都可以转到CANCELLED
        logger.info(f"Task {task_id}: {previous.value} → {target_state.value}")
        return True

    def cancel_task(self, task_id: str, reason: str = "user_cancelled") -> bool:
        """取消任务"""
        task = self._tasks.get(task_id)
        if not task:
            return False
        # 从任何活跃状态都可以转到CANCELLED
        if task.current_state in (TaskState.COMPLETED, TaskState.CANCELLED, TaskState.ERROR):
            return False
        previous = task.current_state
        task.current_state = TaskState.CANCELLED
        task.updated_at = time.time()
        task.execution_steps.append({
            "action": "cancelled",
            "reason": reason,
            "timestamp": task.updated_at,
        })
        self._client_tasks.pop(self._client_key(task.client_id, task.session_id), None)
        self._notify_state(task, previous)
        logger.info(f"Task {task_id} cancelled: {reason}")
        return True

    def correct_task(self, task_id: str) -> bool:
        """纠错：暂停当前任务，清除错误目标"""
        task = self._tasks.get(task_id)
        if not task:
            return False
        # 回到UNDERSTANDING等待重新输入
        if task.current_state in (TaskState.CONFIRMING, TaskState.EXECUTING, TaskState.UNDERSTANDING):
            previous = task.current_state
            task.current_state = TaskState.UNDERSTANDING
            task.resolved_target = None
            task.arguments = {}
            task.updated_at = time.time()
            task.execution_steps.append({
                "action": "corrected",
                "timestamp": task.updated_at,
            })
            logger.info(f"Task {task_id} corrected")
            self._notify_state(task, previous)
            return True
        return False

    def set_error(self, task_id: str, error_code: ErrorCode, error_message: str):
        """设置任务错误"""
        task = self._tasks.get(task_id)
        if not task:
            return
        previous = task.current_state
        task.current_state = TaskState.ERROR
        task.last_error = f"{error_code.value}: {error_message}"
        task.updated_at = time.time()
        task.execution_steps.append({
            "action": "error",
            "errorCode": error_code.value,
            "errorMessage": error_message,
            "timestamp": task.updated_at,
        })
        # ERROR 是终态：和完成/取消一样释放该客户端的"当前任务"，否则下一句话会一直
        # 被"当前任务尚未结束"拒绝，只能断线重连才恢复。
        key = self._client_key(task.client_id, task.session_id)
        if self._client_tasks.get(key) == task_id:
            self._client_tasks.pop(key, None)
        self._notify_state(task, previous)
        logger.error(f"Task {task_id} error: {error_code.value} - {error_message}")

    def complete_task(self, task_id: str):
        """完成任务"""
        task = self._tasks.get(task_id)
        if not task:
            return
        if self.transition(task_id, TaskState.COMPLETED):
            self._client_tasks.pop(self._client_key(task.client_id, task.session_id), None)

    def record_evidence(self, task_id: str, source: str, payload: dict):
        """记录任务的执行证据"""
        task = self._tasks.get(task_id)
        if not task:
            return
        task.execution_steps.append({
            "type": "evidence",
            "source": source,
            "payload": payload,
            "timestamp": time.time(),
        })

    def record_undo(self, task_id: str):
        """记录任务被撤销的步骤，不改变其当前状态"""
        task = self._tasks.get(task_id)
        if not task:
            return
        task.execution_steps.append({
            "action": "rolled_back",
            "timestamp": time.time(),
        })

    def set_undo_token(self, task_id: str, undo_token: str):
        """设置undo token"""
        task = self._tasks.get(task_id)
        if task:
            task.undo_token = undo_token
            task.undo_available = True

    def clear_undo(self, task_id: str):
        """清除undo可用性"""
        task = self._tasks.get(task_id)
        if task:
            task.undo_available = False
            task.undo_token = None

    def get_undo_token(self, task_id: str) -> Optional[str]:
        task = self._tasks.get(task_id)
        return task.undo_token if task and task.undo_available else None

    def remove_client(self, client_id: str, session_id: str = ""):
        """客户端断开时清理"""
        task_id = self._client_tasks.pop(self._client_key(client_id, session_id), None)
        if not task_id and not session_id:
            prefix = f"{client_id}\x1f"
            key = next((key for key in self._client_tasks if key.startswith(prefix)), None)
            if key:
                task_id = self._client_tasks.pop(key, None)
        if task_id:
            task = self._tasks.get(task_id)
            if task and task.current_state in (TaskState.CONFIRMING, TaskState.EXECUTING):
                # 断线时不自动继续待确认的write动作
                self.cancel_task(task_id, "client_disconnect")

    # ── 任务树遍历 ──────────────────────────────────────────

    def get_children(self, task_id: str) -> List[Task]:
        """获取指定任务的直接子任务列表。"""
        child_ids = self._children_index.get(task_id, [])
        return [self._tasks[cid] for cid in child_ids if cid in self._tasks]

    def get_subtree(self, root_task_id: str) -> List[Task]:
        """获取以 root_task_id 为根的所有任务（含根本身），按创建时间排序。"""
        result = [
            task for task in self._tasks.values()
            if task.root_task_id == root_task_id
        ]
        result.sort(key=lambda t: t.created_at)
        return result

    def create_subtask(
        self,
        parent_task_id: str,
        user_input: str = "",
        *,
        selected_action: str = "",
    ) -> Optional[Task]:
        """在同一 root 下创建并行子任务（区别于 create_revision 的修订语义）。

        子任务继承 parent 的 session_id/client_id/conversation_id/root_task_id，
        revision 保持 parent 的 revision（不递增），用于表示同一执行轮次内的
        并行分支，而非历史修订。
        """
        parent = self._tasks.get(parent_task_id)
        if not parent:
            return None
        subtask = self.create_task(
            parent.session_id,
            parent.client_id,
            user_input or parent.user_input,
            conversation_id=parent.conversation_id,
            root_task_id=parent.root_task_id,
            parent_task_id=parent.task_id,
            revision=parent.revision,  # 不递增，表示并行而非修订
        )
        if selected_action:
            subtask.selected_action = selected_action
        return subtask

    # ── TaskGraph 生成（从真实 Task 状态派生） ────────────────

    def build_task_graph(self, root_task_id: str) -> Optional[Dict[str, Any]]:
        """从 TaskManager 真实状态构建 TaskGraph DAG。

        根据任务的真实执行路径动态生成节点：
        - 每个任务始终产生 INPUT 和 STATUS_FEEDBACK 节点
        - UNDERSTANDING 状态产生 INTENT_RESOLUTION 和 CONTEXT_BINDING 节点
        - CONFIRMING 状态产生 CONFIRMATION 节点（仅 risk_level 为 WRITE/CRITICAL）
        - EXECUTING 状态产生 ACTION_EXECUTION 节点
        - COMPLETED 状态使 STATUS_FEEDBACK 标记为 COMPLETED
        - ERROR/CANCELLED 状态对应 ERROR/CANCELLED

        不硬编码固定的节点拓扑——低风险查询任务不会出现 CONFIRMATION 节点。
        """
        tasks = self.get_subtree(root_task_id)
        if not tasks:
            return None

        root = tasks[0]
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []

        # 计算图级别聚合状态
        graph_status = self._aggregate_status(tasks)

        for task in tasks:
            task_nodes, task_edges = self._task_to_dag_nodes(task)
            nodes.extend(task_nodes)
            edges.extend(task_edges)

        # 跨任务边：parent → child 首节点
        for task in tasks:
            if task.parent_task_id and task.parent_task_id != task.task_id:
                parent_last_node = f"{task.parent_task_id}:status_feedback"
                child_first_node = f"{task.task_id}:input"
                # 判断 revision 还是 subtask
                parent = self._tasks.get(task.parent_task_id)
                if parent and task.revision > parent.revision:
                    edge_type = "revision"
                else:
                    edge_type = "subtask"
                edges.append({
                    "source": parent_last_node,
                    "target": child_first_node,
                    "type": edge_type,
                    "label": f"revision {task.revision}" if edge_type == "revision" else "subtask",
                })

        return {
            "rootTaskId": root_task_id,
            "revision": max(t.revision for t in tasks),
            "status": graph_status,
            "createdAt": root.created_at,
            "updatedAt": max(t.updated_at for t in tasks),
            "context": {
                "userInput": root.user_input,
                "clientId": root.client_id,
                "sessionId": root.session_id,
                "conversationId": root.conversation_id,
            },
            "nodes": nodes,
            "edges": edges,
            "evidence": self._extract_evidence(tasks),
        }

    @staticmethod
    def _extract_evidence(tasks: List[Task]) -> List[Dict[str, Any]]:
        evidence_list = []
        for task in tasks:
            idx = 1
            for step in task.execution_steps:
                if step.get("type") == "evidence":
                    evidence_list.append({
                        "id": f"{task.task_id}:ev-{idx}",
                        "taskId": task.task_id,
                        "source": step.get("source", "unknown"),
                        "payload": step.get("payload", {}),
                        "timestamp": step.get("timestamp", 0),
                    })
                    idx += 1
        return evidence_list

    @staticmethod
    def _aggregate_status(tasks: List[Task]) -> str:
        """从所有子任务聚合图级别状态。"""
        states = {t.current_state for t in tasks}
        if TaskState.ERROR in states:
            return TaskState.ERROR.value
        if TaskState.EXECUTING in states:
            return TaskState.EXECUTING.value
        if TaskState.CONFIRMING in states:
            return TaskState.CONFIRMING.value
        if TaskState.UNDERSTANDING in states:
            return TaskState.UNDERSTANDING.value
        if TaskState.LISTENING in states:
            return TaskState.LISTENING.value
        if all(s == TaskState.CANCELLED for s in states):
            return TaskState.CANCELLED.value
        if all(s in (TaskState.COMPLETED, TaskState.CANCELLED) for s in states):
            return TaskState.COMPLETED.value
        if TaskState.CANCELLED in states:
            return TaskState.CANCELLED.value
        return TaskState.IDLE.value

    @staticmethod
    def _task_to_dag_nodes(task: Task) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """将单个 Task 的真实状态映射为 DAG 节点列表和内部边列表。

        节点只在真实执行路径中出现。例如 risk_level=read 的任务
        不会产生 CONFIRMATION 节点。
        """
        tid = task.task_id
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        prev_node_id: Optional[str] = None

        def _node(suffix: str, node_type: str, title: str, status: str,
                  started_at: Optional[float] = None,
                  finished_at: Optional[float] = None,
                  input_data: Optional[Dict] = None,
                  output_data: Optional[Dict] = None,
                  error: Optional[str] = None,
                  evidence_refs: Optional[List[str]] = None) -> str:
            node_id = f"{tid}:{suffix}"
            nodes.append({
                "id": node_id,
                "rootTaskId": task.root_task_id,
                "parentTaskId": task.parent_task_id,
                "type": node_type,
                "title": title,
                "status": status,
                "revision": task.revision,
                "startedAt": started_at,
                "finishedAt": finished_at,
                "input": input_data,
                "output": output_data,
                "error": error,
                "evidenceRefs": evidence_refs or [],
            })
            return node_id

        def _edge(source: str, target: str, edge_type: str = "sequence"):
            edges.append({
                "source": source,
                "target": target,
                "type": edge_type,
                "label": "",
            })

        # 已经过了哪些阶段？从 execution_steps 推断
        reached_states = {TaskState.LISTENING}  # create_task 时初始 LISTENING
        for step in task.execution_steps:
            if "to" in step:
                try:
                    reached_states.add(TaskState(step["to"]))
                except ValueError:
                    pass
        reached_states.add(task.current_state)

        # ① 用户输入节点（始终存在）
        input_status = "COMPLETED" if len(reached_states) > 1 else task.current_state.value
        prev_node_id = _node(
            "input", "USER_INPUT", "用户输入",
            input_status,
            started_at=task.created_at,
            finished_at=task.created_at,
            input_data={"userInput": task.user_input} if task.user_input else None,
        )

        # ② 意图解析节点（UNDERSTANDING 及之后出现）
        if any(s in reached_states for s in (
            TaskState.UNDERSTANDING, TaskState.CONFIRMING,
            TaskState.EXECUTING, TaskState.COMPLETED,
        )):
            understanding_ts = _find_step_ts(task.execution_steps, "UNDERSTANDING")
            intent_status = (
                "COMPLETED" if any(s in reached_states for s in (
                    TaskState.CONFIRMING, TaskState.EXECUTING, TaskState.COMPLETED
                )) else task.current_state.value
            )
            node_id = _node(
                "intent_resolution", "INTENT_RESOLUTION", "意图解析",
                intent_status,
                started_at=understanding_ts,
                finished_at=understanding_ts,
                input_data={"transcript": task.user_input},
                output_data={
                    "intent": task.resolved_intent,
                    "action": task.selected_action,
                } if task.resolved_intent else None,
            )
            _edge(prev_node_id, node_id)
            prev_node_id = node_id

            # 上下文绑定节点（有 resolved_target 时）
            if task.resolved_target is not None:
                ctx_node_id = _node(
                    "context_binding", "CONTEXT_BINDING", "对象定位",
                    intent_status,
                    started_at=understanding_ts,
                    finished_at=understanding_ts,
                    input_data={"resolvedTarget": task.resolved_target},
                )
                _edge(prev_node_id, ctx_node_id)
                prev_node_id = ctx_node_id

        # ③ 确认节点（仅 WRITE/CRITICAL 且真正进入 CONFIRMING 时）
        if TaskState.CONFIRMING in reached_states:
            confirming_ts = _find_step_ts(task.execution_steps, "CONFIRMING")
            # 确认结束的标志：离开 CONFIRMING
            left_confirming = any(
                s in reached_states for s in (
                    TaskState.EXECUTING, TaskState.COMPLETED,
                    TaskState.CANCELLED,
                )
            )
            confirm_status = (
                "COMPLETED" if left_confirming
                else "CANCELLED" if task.current_state == TaskState.CANCELLED
                else task.current_state.value
            )
            node_id = _node(
                "confirmation", "CONFIRMATION", "任务确认",
                confirm_status,
                started_at=confirming_ts,
                input_data={
                    "riskLevel": task.risk_level.value,
                    "action": task.selected_action,
                },
            )
            _edge(prev_node_id, node_id)
            prev_node_id = node_id

        # ④ 执行节点（EXECUTING 及之后）
        if any(s in reached_states for s in (
            TaskState.EXECUTING, TaskState.COMPLETED,
        )):
            executing_ts = _find_step_ts(task.execution_steps, "EXECUTING")
            completed_ts = _find_step_ts(task.execution_steps, "COMPLETED")
            exec_status = (
                "COMPLETED" if TaskState.COMPLETED in reached_states
                else "ERROR" if task.current_state == TaskState.ERROR
                else task.current_state.value
            )
            
            # 收集该节点的证据引用
            ev_refs = []
            idx = 1
            for step in task.execution_steps:
                if step.get("type") == "evidence":
                    ev_refs.append(f"{tid}:ev-{idx}")
                    idx += 1

            node_id = _node(
                "action_execution", "ACTION_EXECUTION", f"执行 {task.selected_action}",
                exec_status,
                started_at=executing_ts,
                finished_at=completed_ts,
                input_data={
                    "actionName": task.selected_action,
                    "arguments": task.arguments,
                },
                error=task.last_error if task.current_state == TaskState.ERROR else None,
                evidence_refs=ev_refs,
            )
            _edge(prev_node_id, node_id)
            prev_node_id = node_id

        # ④.5 ROLLED_BACK 节点（如果有 undo 操作）
        rollback_step = next((s for s in task.execution_steps if s.get("action") == "rolled_back"), None)
        if rollback_step:
            rollback_ts = rollback_step["timestamp"]
            rb_node_id = _node(
                "undo_rollback", "UNDO_ROLLBACK", f"撤销 {task.selected_action}",
                "COMPLETED",
                started_at=rollback_ts,
                finished_at=rollback_ts,
                input_data={"action": task.selected_action},
            )
            _edge(prev_node_id, rb_node_id)
            prev_node_id = rb_node_id

        # ⑤ 状态反馈节点（始终存在，反映最终状态）
        final_ts = task.updated_at
        feedback_status = task.current_state.value
        _node(
            "status_feedback", "STATUS_FEEDBACK", "状态反馈",
            feedback_status,
            started_at=final_ts,
            finished_at=final_ts if task.current_state in (
                TaskState.COMPLETED, TaskState.CANCELLED, TaskState.ERROR,
            ) else None,
            output_data={"state": task.current_state.value},
            error=task.last_error,
        )
        _edge(prev_node_id, f"{tid}:status_feedback")

        return nodes, edges


def _find_step_ts(steps: List[Dict[str, Any]], target_state: str) -> Optional[float]:
    """在 execution_steps 中查找第一次转入 target_state 的时间戳。"""
    for step in steps:
        if step.get("to") == target_state:
            return step.get("timestamp")
    return None
