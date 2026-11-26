"""
MetricsCollector - 性能指标和可观测性

记录阶段时间、计算P50/P95/P99、成功率等。
指标来自真实日志，不写死。
导出: logs/competition_metrics.jsonl, .cache/competition-metrics-<时间戳>/competition_metrics_summary.{json,csv}
（不再写仓库里已提交的 reports/，那里是存档的证据。）
"""

from __future__ import annotations

import os
import time
import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from collections import defaultdict

logger = logging.getLogger(__name__)

# 汇总报告默认写到仓库 .cache 下每次运行新建的带时间戳目录，绝不覆盖已提交的 reports/。
DEFAULT_REPORT_ROOT = Path(__file__).resolve().parents[2] / ".cache"

# 所有阶段
STAGES = [
    "gesture_received",
    "pointer_resolved",
    "speech_received",
    "intent_resolved",
    "confirmation_requested",
    "confirmation_received",
    "action_sent",
    "action_started",
    "action_completed",
    "frontend_render_completed",
]


@dataclass
class StageEvent:
    """阶段事件"""
    task_id: str
    stage: str
    timestamp: float
    metadata: Dict = field(default_factory=dict)


@dataclass
class TaskMetrics:
    """单个任务的指标"""
    task_id: str
    events: List[StageEvent] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)

    def add_event(self, stage: str, metadata: Optional[Dict] = None):
        self.events.append(StageEvent(
            task_id=self.task_id,
            stage=stage,
            timestamp=time.time(),
            metadata=metadata or {},
        ))

    def get_stage_time_ms(self, stage_start: str, stage_end: str) -> Optional[float]:
        """计算两个阶段之间的耗时(ms)"""
        start_ev = next((e for e in self.events if e.stage == stage_start), None)
        end_ev = next((e for e in self.events if e.stage == stage_end), None)
        if not start_ev or not end_ev:
            return None
        return (end_ev.timestamp - start_ev.timestamp) * 1000

    def get_end_to_end_ms(self) -> Optional[float]:
        """端到端耗时(gesture_received → frontend_render_completed)"""
        return self.get_stage_time_ms("gesture_received", "frontend_render_completed")


class MetricsCollector:
    """性能指标采集器"""

    def __init__(self, log_dir: str = "logs", report_dir: Optional[str] = None):
        self._tasks: Dict[str, TaskMetrics] = {}
        self._lock = threading.Lock()
        self._log_dir = log_dir
        self._report_dir = report_dir or str(
            DEFAULT_REPORT_ROOT / f"competition-metrics-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        )
        self._jsonl_path = os.path.join(log_dir, "competition_metrics.jsonl")

        # 累计统计
        self._action_invocations = defaultdict(int)  # action_name -> count
        self._param_validation_failures = 0
        self._message_duplicates = 0
        self._message_expired = 0
        self._task_cancelled = 0
        self._task_corrected = 0
        self._undo_success = 0
        self._undo_failed = 0

        os.makedirs(log_dir, exist_ok=True)

    @property
    def report_dir(self) -> str:
        return self._report_dir

    def start_task(self, task_id: str):
        """开始跟踪任务"""
        with self._lock:
            self._tasks[task_id] = TaskMetrics(task_id=task_id)

    def record_event(self, task_id: str, stage: str, metadata: Optional[Dict] = None):
        """记录阶段事件"""
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                task = TaskMetrics(task_id=task_id)
                self._tasks[task_id] = task
            task.add_event(stage, metadata)

        # 同时写入JSONL
        self._write_jsonl({
            "task_id": task_id,
            "stage": stage,
            "timestamp": time.time(),
            "metadata": metadata or {},
        })

    def record_action_invocation(self, action_name: str):
        """记录动作调用"""
        with self._lock:
            self._action_invocations[action_name] += 1

    def record_param_validation_failure(self):
        self._param_validation_failures += 1

    def record_message_duplicate(self):
        self._message_duplicates += 1

    def record_message_expired(self):
        self._message_expired += 1

    def record_cancel(self):
        self._task_cancelled += 1

    def record_correct(self):
        self._task_corrected += 1

    def record_undo_success(self):
        self._undo_success += 1

    def record_undo_failed(self):
        self._undo_failed += 1

    def _write_jsonl(self, record: dict):
        """写入JSONL日志"""
        try:
            with open(self._jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning(f"Failed to write metrics JSONL: {e}")

    def _percentile(self, values: List[float], p: float) -> float:
        """计算百分位数"""
        if not values:
            return 0.0
        sorted_vals = sorted(values)
        idx = int(len(sorted_vals) * p / 100)
        idx = min(idx, len(sorted_vals) - 1)
        return sorted_vals[idx]

    def generate_summary(self) -> dict:
        """生成汇总报告"""
        with self._lock:
            # 计算端到端耗时
            e2e_times = []
            stage_times = defaultdict(list)
            success_count = 0
            failure_count = 0

            for task in self._tasks.values():
                e2e = task.get_end_to_end_ms()
                if e2e is not None:
                    e2e_times.append(e2e)

                # 各阶段耗时
                for i in range(len(task.events) - 1):
                    stage_name = task.events[i].stage
                    next_stage = task.events[i + 1].stage
                    duration = (task.events[i + 1].timestamp - task.events[i].timestamp) * 1000
                    stage_times[f"{stage_name}→{next_stage}"].append(duration)

                # 成功/失败
                completed = any(e.stage == "action_completed" for e in task.events)
                if completed:
                    success_count += 1
                else:
                    has_error = any(e.stage == "action_completed" and e.metadata.get("error") for e in task.events)
                    if has_error:
                        failure_count += 1

            total = success_count + failure_count
            success_rate = success_count / total if total > 0 else 0.0
            failure_rate = failure_count / total if total > 0 else 0.0

            summary = {
                "generated_at": time.time(),
                "total_tasks": len(self._tasks),
                "success_count": success_count,
                "failure_count": failure_count,
                "success_rate": round(success_rate, 4),
                "failure_rate": round(failure_rate, 4),
                "cancel_count": self._task_cancelled,
                "correct_count": self._task_corrected,
                "undo_success": self._undo_success,
                "undo_failed": self._undo_failed,
                "end_to_end_ms": {
                    "p50": round(self._percentile(e2e_times, 50), 2),
                    "p95": round(self._percentile(e2e_times, 95), 2),
                    "p99": round(self._percentile(e2e_times, 99), 2),
                    "count": len(e2e_times),
                },
                "stage_times_ms": {
                    stage: {
                        "p50": round(self._percentile(times, 50), 2),
                        "p95": round(self._percentile(times, 95), 2),
                    }
                    for stage, times in stage_times.items()
                },
                "action_invocations": dict(self._action_invocations),
                "param_validation_failures": self._param_validation_failures,
                "message_duplicates": self._message_duplicates,
                "message_expired": self._message_expired,
            }

        # 写入报告文件（目录在第一次生成时才创建）
        try:
            os.makedirs(self._report_dir, exist_ok=True)
        except Exception as e:
            logger.warning(f"Failed to create metrics report dir: {e}")
        report_path = os.path.join(self._report_dir, "competition_metrics_summary.json")
        try:
            with open(report_path, "w", encoding="utf-8") as f:
                json.dump(summary, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.warning(f"Failed to write metrics summary: {e}")

        # CSV导出
        csv_path = os.path.join(self._report_dir, "competition_metrics_summary.csv")
        try:
            with open(csv_path, "w", encoding="utf-8") as f:
                f.write("metric,value\n")
                for key, val in summary.items():
                    if isinstance(val, dict):
                        for subkey, subval in val.items():
                            f.write(f"{key}.{subkey},{subval}\n")
                    elif isinstance(val, (int, float)):
                        f.write(f"{key},{val}\n")
        except Exception as e:
            logger.warning(f"Failed to write metrics CSV: {e}")

        return summary
