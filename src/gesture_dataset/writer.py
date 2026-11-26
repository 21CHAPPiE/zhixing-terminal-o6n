#!/usr/bin/env python3
"""
writer.py — 有界写盘队列，NPZ + JSONL 写入。

- 后台线程写盘，不阻塞推理线程
- 队列最大长度可配（默认 4）
- 队列满时拒绝新任务
- NPZ 写入失败时不写 manifest
- 退出时等待所有任务完成
"""

from __future__ import annotations
from typing import Optional, Dict, Any, List, Tuple
import os
import json
import time
import threading
import queue as queue_mod
import logging
import tempfile
import numpy as np

from .schema import (
    ClipMetadata,
    CollectorConfig,
    DEFAULT_CONFIG,
    NPZ_KEYS,
    metadata_to_dict,
)

logger = logging.getLogger(__name__)


class WriteTask:
    """单个写盘任务。"""
    __slots__ = ("arrays", "metadata", "npz_path", "done_event", "error")

    def __init__(self, arrays: Dict[str, np.ndarray], metadata: ClipMetadata,
                 npz_path: str):
        self.arrays = arrays
        self.metadata = metadata
        self.npz_path = npz_path
        self.done_event = threading.Event()
        self.error: Optional[Exception] = None

    def is_done(self) -> bool:
        return self.done_event.is_set()

    def wait(self, timeout: float = 10.0) -> bool:
        return self.done_event.wait(timeout)


class DatasetWriter:
    """
    有界写盘队列。后台线程顺序写入 NPZ 和 manifest.jsonl。
    """

    def __init__(self, output_dir: str,
                 config: CollectorConfig = DEFAULT_CONFIG):
        self.output_dir = os.path.abspath(output_dir)
        self.clips_dir = os.path.join(self.output_dir, "clips")
        self.rejected_dir = os.path.join(self.output_dir, "rejected")
        self.manifest_path = os.path.join(self.output_dir, "manifest.jsonl")
        self.cfg = config

        os.makedirs(self.clips_dir, exist_ok=True)
        os.makedirs(self.rejected_dir, exist_ok=True)

        self._queue: queue_mod.Queue = queue_mod.Queue(maxsize=config.writer_queue_max)
        self._stop_flag = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._tasks_in_flight = 0
        self._accepting = False

    def start(self):
        """启动写盘线程。"""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_flag.clear()
        self._accepting = True
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="dataset-writer")
        self._thread.start()
        logger.info("DatasetWriter started (queue_max=%d)", self.cfg.writer_queue_max)

    def stop(self, timeout: float = 10.0):
        """停止写盘线程，等待所有任务完成。"""
        self._stop_flag.set()
        self._accepting = False
        # 发送哨兵
        try:
            self._queue.put_nowait(None)
        except queue_mod.Full:
            pass
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                raise TimeoutError("dataset writer did not drain before timeout")
        logger.info("DatasetWriter stopped")

    def queue_size(self) -> int:
        """当前队列长度。"""
        return self._queue.qsize()

    def is_full(self) -> bool:
        """队列是否已满。"""
        return self._queue.full()

    def submit(self, arrays: Dict[str, np.ndarray], metadata: ClipMetadata) -> bool:
        """
        提交写盘任务。返回 False 表示队列满。

        arrays: NPZ 中要保存的数组
        metadata: clip 元数据
        """
        return self.submit_batch([(arrays, metadata)])

    def submit_batch(self, items) -> bool:
        """原子排队一个 clip；both_same 的两只手共用一个队列槽。"""
        if not self._accepting:
            return False
        tasks = []
        for arrays, metadata in items:
            # 确定保存路径
            if metadata.status == "saved":
                npz_path = os.path.join(self.clips_dir, f"{metadata.sample_id}.npz")
            else:
                npz_path = os.path.join(self.rejected_dir, f"{metadata.sample_id}.npz")
            tasks.append(WriteTask(arrays, metadata, npz_path))
        try:
            self._queue.put_nowait(tasks)
            with self._lock:
                self._tasks_in_flight += 1
            return True
        except queue_mod.Full:
            logger.warning("Write queue full, rejecting clip batch")
            return False

    def _run(self):
        """后台写盘线程主循环。"""
        while not self._stop_flag.is_set():
            try:
                task = self._queue.get(timeout=1.0)
            except queue_mod.Empty:
                continue
            if task is None:
                break  # 哨兵
            self._process_batch(task)
            with self._lock:
                self._tasks_in_flight = max(0, self._tasks_in_flight - 1)
        # 处理剩余任务
        while True:
            try:
                task = self._queue.get_nowait()
            except queue_mod.Empty:
                break
            if task is None:
                continue
            self._process_batch(task)
            with self._lock:
                self._tasks_in_flight = max(0, self._tasks_in_flight - 1)

    def _process_batch(self, tasks):
        """批内全成功或全部降级为 rejected，避免 both_same 半组成功。"""
        if len(tasks) == 1:
            self._process_task(tasks[0])
            return
        temporary = []
        committed = []
        try:
            if any(task.metadata.status != "saved" for task in tasks):
                for task in tasks:
                    task.metadata.status = "rejected"
                    task.metadata.file_path = ""
                self._append_manifests([task.metadata for task in tasks])
                return
            for task in tasks:
                fd, temp_path = tempfile.mkstemp(
                    prefix=f".{task.metadata.sample_id}.", suffix=".npz",
                    dir=self.clips_dir)
                os.close(fd)
                temporary.append((task, temp_path))
                np.savez_compressed(temp_path, **task.arrays)
                with open(temp_path, "r+b") as saved_file:
                    os.fsync(saved_file.fileno())
            for task, temp_path in temporary:
                os.replace(temp_path, task.npz_path)
                committed.append(task.npz_path)
                task.metadata.file_path = os.path.relpath(
                    task.npz_path, self.output_dir).replace(os.sep, "/")
            self._append_manifests([task.metadata for task in tasks])
        except Exception as exc:
            logger.error("Batch write failed: %s", exc)
            for path in committed:
                try:
                    os.unlink(path)
                except OSError:
                    pass
            for task in tasks:
                task.error = exc
                task.metadata.status = "rejected"
                task.metadata.file_path = ""
                task.metadata.rejection_reason = "; ".join(filter(None, (
                    task.metadata.rejection_reason, f"write_error:{exc}")))
            try:
                self._append_manifests([task.metadata for task in tasks])
            except Exception:
                pass
        finally:
            for _, temp_path in temporary:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            for task in tasks:
                task.done_event.set()

    def _process_task(self, task: WriteTask):
        """处理单个写盘任务。"""
        try:
            # 1. 写 NPZ
            if task.metadata.status == "saved":
                os.makedirs(os.path.dirname(task.npz_path), exist_ok=True)
                fd, temp_path = tempfile.mkstemp(
                    prefix=f".{task.metadata.sample_id}.", suffix=".npz",
                    dir=os.path.dirname(task.npz_path))
                os.close(fd)
                try:
                    np.savez_compressed(temp_path, **task.arrays)
                    with open(temp_path, "r+b") as saved_file:
                        os.fsync(saved_file.fileno())
                    os.replace(temp_path, task.npz_path)
                finally:
                    if os.path.exists(temp_path):
                        os.unlink(temp_path)

            # 2. 写 manifest (追加模式)
            task.metadata.file_path = (
                os.path.relpath(task.npz_path, self.output_dir).replace(os.sep, "/")
                if task.metadata.status == "saved" else "")
            self._append_manifest(task.metadata)

            logger.info("Saved sample %s -> %s", task.metadata.sample_id,
                        task.npz_path if task.metadata.status == "saved" else "(rejected)")

        except Exception as e:
            task.error = e
            logger.error("Write failed for %s: %s", task.metadata.sample_id, e)
            # NPZ 写入失败 → 不写成功 manifest
            if task.metadata.status == "saved":
                try:
                    if os.path.exists(task.npz_path):
                        os.unlink(task.npz_path)
                except OSError:
                    pass
                task.metadata.status = "rejected"
                task.metadata.rejection_reason = f"write_error:{e}"
                # 仍然写入 manifest 作为 rejected 记录
                try:
                    task.metadata.file_path = ""
                    self._append_manifest(task.metadata)
                except Exception:
                    pass
        finally:
            task.done_event.set()

    def _append_manifest(self, metadata: ClipMetadata):
        """用一次 append write 写完整 JSONL 记录并同步到磁盘。"""
        self._append_manifests([metadata])

    def _append_manifests(self, metadata_items):
        """一次系统调用追加同一 clip 的全部记录。"""
        payload = "".join(
            json.dumps(metadata_to_dict(metadata), ensure_ascii=False,
                       separators=(",", ":")) + "\n"
            for metadata in metadata_items).encode("utf-8")
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY
        fd = os.open(self.manifest_path, flags, 0o644)
        try:
            written = os.write(fd, payload)
            if written != len(payload):
                raise IOError("short manifest append")
            os.fsync(fd)
        finally:
            os.close(fd)


def arrays_from_frames(frames, scores_list, config: CollectorConfig = DEFAULT_CONFIG) -> Dict[str, np.ndarray]:
    """
    将 TrackedHand 帧列表转为 NPZ 数组字典。

    Args:
        frames: List[TrackedHand]
        scores_list: 与 frames 等长的 scores 列表（如果 frames 中 scores 为 None 则用 NaN）
        config: 配置

    Returns:
        dict of np.ndarray
    """
    n = len(frames)
    if n == 0:
        return {}

    landmarks = np.stack([f.landmarks for f in frames])  # [T, 21, 3]

    # scores: [T, 21]
    scores_arr = np.full((n, 21), np.nan, dtype=np.float32)
    for i, f in enumerate(frames):
        if f.scores is not None and len(f.scores) >= 21:
            scores_arr[i] = np.asarray(f.scores[:21], dtype=np.float32)

    # bbox: [T, 4]
    bbox_arr = np.array([f.bbox for f in frames], dtype=np.float32)

    # wrist: [T, 2]
    wrist_arr = np.array([f.wrist for f in frames], dtype=np.float32)

    # frame_id: [T]
    frame_id_arr = np.array([f.frame_id for f in frames], dtype=np.int64)

    # timestamp_monotonic: [T]
    ts_arr = np.array([f.timestamp_monotonic for f in frames], dtype=np.float64)

    # detected_handedness: [T]
    handness_arr = np.array([f.detected_handedness for f in frames], dtype=np.int32)

    # handedness_confidence: [T]
    handness_conf_arr = np.array([f.handedness_confidence for f in frames], dtype=np.float32)

    # ambiguous: [T]
    amb_arr = np.array([f.ambiguous for f in frames], dtype=bool)

    # valid: [T]
    valid_arr = np.array([f.valid for f in frames], dtype=bool)

    return {
        "landmarks": landmarks,
        "scores": scores_arr,
        "bbox": bbox_arr,
        "wrist": wrist_arr,
        "frame_id": frame_id_arr,
        "timestamp_monotonic": ts_arr,
        "detected_handedness": handness_arr,
        "handedness_confidence": handness_conf_arr,
        "ambiguous": amb_arr,
        "valid": valid_arr,
    }
