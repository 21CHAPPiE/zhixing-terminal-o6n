#!/usr/bin/env python3
"""
schema.py — 静态手势数据采集的核心常量、标签定义和数据结构。

所有采集相关参数集中在此，避免配置散落在代码中。
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import numpy as np

# ── 采集器版本 ────────────────────────────────────────────────────────────────
COLLECTOR_VERSION = "1.0.0"

# ── 标签定义（固定 8 个静态类别）──────────────────────────────────────────────
LABELS: Dict[int, str] = {
    0: "none",
    1: "open_palm",
    2: "fist",
    3: "pinch",
    4: "ok",
    5: "victory",
    6: "thumb_up",
    7: "index_curl",
}

LABEL_TO_ID: Dict[str, int] = {v: k for k, v in LABELS.items()}

# 不参与静态分类的动态/双手动作
EXCLUDED_LABELS = frozenset({
    "wave", "scale_drag", "zoom_in", "zoom_out",
    "rotate_left", "rotate_right", "voice_activate", "exit_system",
})

# ── 采集模式 ───────────────────────────────────────────────────────────────────
MODE_SINGLE = "single"
MODE_BOTH_SAME = "both_same"
VALID_MODES = frozenset({MODE_SINGLE, MODE_BOTH_SAME})

# ── 管线来源标识 ──────────────────────────────────────────────────────────────
PIPELINE_GOLD = "gold"
PIPELINE_MEDIAPIPE = "mediapipe"
VALID_PIPELINES = frozenset({PIPELINE_GOLD, PIPELINE_MEDIAPIPE})

# ── handedness 来源 ───────────────────────────────────────────────────────────
HANDEDNESS_SOURCE_POSITION = "screen_position"
HANDEDNESS_SOURCE_MODEL = "model_handedness"

# ── 关键点数量 ────────────────────────────────────────────────────────────────
NUM_KEYPOINTS = 21

# ── 默认采集参数 ──────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class CollectorConfig:
    """所有可配置参数集中在此 dataclass。"""
    # 采集时序
    countdown_seconds: float = 1.0
    clip_seconds: float = 1.5
    sample_hz: int = 15
    min_valid_frames: int = 15
    min_valid_frame_ratio: float = 0.80
    max_lost_frames: int = 3
    max_ambiguous_ratio: float = 0.10

    # 摄像头
    camera_width: int = 1280
    camera_height: int = 720
    camera_fps: int = 30

    # 跟踪
    track_max_lost: int = 3
    track_wrist_weight: float = 0.55
    track_bbox_center_weight: float = 0.25
    track_iou_weight: float = 0.20
    track_max_match_distance: float = 0.5  # 归一化距离阈值
    track_ambiguous_threshold: float = 0.15  # 两个匹配组合成本差值小于此值→ambiguous

    # 写盘
    writer_queue_max: int = 4
    writer_timeout_s: float = 10.0

    # 输出
    save_preview_video: bool = False
    save_raw_images: bool = False

    # 坐标空间
    input_mirrored: bool = False
    coordinate_space: str = "user_mirror"
    output_user_space: bool = True


DEFAULT_CONFIG = CollectorConfig()


# ── 单帧检测数据 ───────────────────────────────────────────────────────────────
@dataclass
class DetectedHand:
    """单帧中检测到的一只手的完整信息。"""
    # 关键点
    landmarks: np.ndarray          # [21, 3] — x, y, z_or_score
    scores: Optional[np.ndarray]   # [21] — 置信度，None→NaN
    bbox: Tuple[int, int, int, int]  # (x1, y1, x2, y2) 像素
    wrist: Tuple[float, float]     # (wx, wy) 像素
    cx: float                      # 框中心 x
    cy: float                      # 框中心 y

    # handedness 信息
    detected_handedness: int = -1  # 0=left, 1=right, -1=unknown
    handedness_confidence: float = float("nan")
    handedness_source: str = HANDEDNESS_SOURCE_POSITION

    # 帧元数据
    frame_id: int = 0
    timestamp_monotonic: float = 0.0


@dataclass
class TrackedHand:
    """TrackManager 输出的稳定轨迹信息。"""
    stable_track_id: int
    detected_handedness: int          # 该帧的 handedness
    handedness_confidence: float
    handedness_source: str
    landmarks: np.ndarray
    scores: Optional[np.ndarray]
    bbox: Tuple[int, int, int, int]
    wrist: Tuple[float, float]
    cx: float
    cy: float
    lost_count: int                    # 连续丢失帧数（0=当前帧可见）
    ambiguous: bool                    # 该帧匹配是否歧义
    valid: bool                        # 该帧数据是否有效
    frame_id: int
    timestamp_monotonic: float


@dataclass
class ClipMetadata:
    """单个 clip 的元数据，用于 manifest。"""
    sample_id: str
    group_id: str
    clip_id: str
    label_id: int
    label_name: str
    person_id: str
    session_id: str
    collection_mode: str
    stable_track_id: int
    dominant_handedness: int           # 片段中出现最多的 handedness
    handedness_source: str
    source_pipeline: str
    camera_id: int
    camera_width: int
    camera_height: int
    camera_fps: int
    actual_sample_hz: float
    input_mirrored: bool
    coordinate_space: str
    landmark_third_dimension: str       # "score" (Gold) or "z" (MediaPipe)
    started_at: float
    ended_at: float
    frame_count: int
    valid_frame_count: int
    valid_frame_ratio: float
    ambiguous_frame_count: int
    ambiguous_frame_ratio: float
    dropped_frame_count: int
    file_path: str
    status: str                         # "saved" / "rejected"
    rejection_reason: str = ""
    collector_version: str = COLLECTOR_VERSION
    # 可选 debug 字段
    rule_predictions: Optional[List[str]] = None
    rule_stabilized_predictions: Optional[List[str]] = None


def metadata_to_dict(meta: ClipMetadata) -> dict:
    """将 ClipMetadata 转换为可序列化的 dict（用于 JSONL）。"""
    d = {}
    for k, v in meta.__dict__.items():
        if isinstance(v, (np.integer,)):
            d[k] = int(v)
        elif isinstance(v, (np.floating,)):
            d[k] = float(v)
        elif isinstance(v, np.ndarray):
            d[k] = v.tolist()
        elif isinstance(v, float) and (np.isnan(v) or np.isinf(v)):
            d[k] = None
        else:
            d[k] = v
    return d


# ── NPZ 数组定义 ──────────────────────────────────────────────────────────────
NPZ_KEYS = (
    "landmarks",            # [T, 21, 3]
    "scores",               # [T, 21]
    "bbox",                 # [T, 4]
    "wrist",                # [T, 2]
    "frame_id",             # [T]
    "timestamp_monotonic",  # [T]
    "detected_handedness",  # [T]
    "handedness_confidence", # [T]
    "ambiguous",            # [T]
    "valid",                # [T]
)
