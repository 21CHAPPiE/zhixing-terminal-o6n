#!/usr/bin/env python3
"""
gesture_pipeline_logic.py — 手势识别流水线的 *纯逻辑* 模块（无 RKNN 依赖）

把 gesture_pipeline.py 里不依赖 RKNN/onnxruntime 的纯函数和常量抽出来，
使得它们可以在非 RK3588 主机（如 PC 端 CI）上做单元测试。

主模块 gesture_pipeline.py 从本文件 re-import 这些符号，行为保持一致。
"""

from typing import List, Optional, Tuple

import numpy as np


# ── 配置常量（来自 gesture_display.py）─────────────────────────────────────────
WRIST_ABOVE_ELBOW_MARGIN = 0.05
MIN_HAND_AREA_PX         = 2500
OVERLAP_IOU_THRESH      = 0.55

# estimate_handedness_from_landmarks 用：手掌越接近正对/背对摄像头时
# |norm_cross| 越大，侧对镜头时趋近 0（几何判断的固有盲区）。
# 两个阈值需要结合真实 21 点样本标定，这里先给出保守起点。
MIN_CROSS_MAGNITUDE = 0.05   # 低于此值视为侧对镜头，判断不可靠，返回 None
CROSS_SATURATION    = 0.35   # |norm_cross| 达到此值时 confidence 视为满分 1.0


# ════════════════════════════════════════════════════════════════════════════════
# 几何 / IoU
# ════════════════════════════════════════════════════════════════════════════════

def box_iou(x1a, y1a, x2a, y2a, x1b, y1b, x2b, y2b) -> float:
    """两轴对齐矩形交并比。坐标均为像素，越界视为 0 交集。"""
    ix1 = max(x1a, x1b); iy1 = max(y1a, y1b)
    ix2 = min(x2a, x2b); iy2 = min(y2a, y2b)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    area_a = max(0, x2a - x1a) * max(0, y2a - y1a)
    area_b = max(0, x2b - x1b) * max(0, y2b - y1b)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


# ════════════════════════════════════════════════════════════════════════════════
# 姿态关键点 (yolov8n-pose 17 points: x)
#   index *3 +0=conf, +1=x, +2=y   (本代码采用此约定，见 get_hand_wrist_xy)
# ════════════════════════════════════════════════════════════════════════════════

KEYPOINT_HUMAN_CONF_IDX = 0   # pose[i*3+0] = confidence
KEYPOINT_HUMAN_X_IDX    = 1   # pose[i*3+1] = x
KEYPOINT_HUMAN_Y_IDX    = 2   # pose[i*3+2] = y

KP_LEFT_ELBOW  = 7
KP_LEFT_WRIST  = 9
KP_RIGHT_ELBOW = 8
KP_RIGHT_WRIST = 10


def kp_conf(pose: np.ndarray, kp: int) -> float:
    return float(pose[kp * 3 + KEYPOINT_HUMAN_CONF_IDX])


def kp_xy(pose: np.ndarray, kp: int) -> Tuple[float, float]:
    return (float(pose[kp * 3 + KEYPOINT_HUMAN_X_IDX]),
            float(pose[kp * 3 + KEYPOINT_HUMAN_Y_IDX]))


def hand_activation_check(pose: Optional[np.ndarray], frame_h: int):
    """
    利用 yolov8-pose 关键点判断是否有手抬起 (腕高于肘)。

    返回 (is_active: bool, active_sides: List[int])
    active_sides ∈ {0 (左), 1 (右)} — 哪一侧腕高于肘 margin*frame_h。
    """
    if pose is None:
        return False, []
    margin = WRIST_ABOVE_ELBOW_MARGIN * frame_h
    active_sides: List[int] = []

    # 左侧：肘 kp7, 腕 kp9 (y 越小越高)
    if (kp_conf(pose, KP_LEFT_ELBOW) > 0.3
            and kp_conf(pose, KP_LEFT_WRIST) > 0.3):
        _, ly_e = kp_xy(pose, KP_LEFT_ELBOW)
        _, ly_w = kp_xy(pose, KP_LEFT_WRIST)
        if ly_w < ly_e - margin:
            active_sides.append(0)

    # 右侧：肘 kp8, 腕 kp10
    if (kp_conf(pose, KP_RIGHT_ELBOW) > 0.3
            and kp_conf(pose, KP_RIGHT_WRIST) > 0.3):
        _, ry_e = kp_xy(pose, KP_RIGHT_ELBOW)
        _, ry_w = kp_xy(pose, KP_RIGHT_WRIST)
        if ry_w < ry_e - margin:
            active_sides.append(1)

    return len(active_sides) > 0, active_sides


def get_hand_wrist_xy(pose: Optional[np.ndarray]) -> dict:
    """
    从姿态提取左右腕坐标，返回 {handness: (wx, wy)}。
    左手 handness=0 (wrist kp9), 右手 handness=1 (wrist kp10)。
    置信度 < 0.3 的关键点被跳过。
    """
    if pose is None:
        return {}
    result = {}
    if kp_conf(pose, KP_LEFT_WRIST) > 0.3:
        result[0] = kp_xy(pose, KP_LEFT_WRIST)
    if kp_conf(pose, KP_RIGHT_WRIST) > 0.3:
        result[1] = kp_xy(pose, KP_RIGHT_WRIST)
    return result


# ════════════════════════════════════════════════════════════════════════════════
# 手势分类映射
# ════════════════════════════════════════════════════════════════════════════════

GESTURE_MAP = {
    'open_palm':   'open_palm',
    'fist':        'fist',
    'pinch':       'pinch',
    'ok':          'ok',
    'peace':       'peace',
    'three':       'three',
    'four':        'four',
    'five':        'five',
    'point':       'point',
    'thumb_up':    'thumb_up',
    'thumb_down':  'thumb_down',
    'wave':        'wave',
    'rock':        'rock',
    'spiderman':   'spiderman',
    'telephone':   'telephone',
    'heart':       'heart',
    'iloveyou':    'iloveyou',
    'six':         'six',
}

GESTURE_CN = {
    '无': '无',
    '张开手掌': '张开手掌',
    '捏合': '捏合',
    'OK': 'OK',
    '握拳': '握拳',
    '挥手': '挥手',
    '大拇指朝上': '大拇指朝上',
    '大拇指朝下': '大拇指朝下',
    '食指弯曲': '食指弯曲',
    '食指指向': '食指指向',
    '胜利': '胜利',
    '三指': '三指',
    '四指': '四指',
    '摇滚': '摇滚',
}


class _FakeHand:
    """测试/快速帮助：用一个简单的命名元组/对象描述 HandTracker 的 Hand。"""
    __slots__ = ('useful', 'handness', 'gesture')

    def __init__(self, useful: bool, handness: int, gesture: str):
        self.useful = useful
        self.handness = handness
        self.gesture = gesture


def classify_gesture(hand) -> str:
    """
    根据 HandTracker 输出的手势标签分类。

    - 未激活 (`useful=False`) → 'none'
    - 已知标签按 GESTURE_MAP 归一化 → 小写标准名
    - HandTracker 输出 'Unknown' → 'open_palm' (默认安全动作)
    - 未在映射中的非标名 → 该名小写后回退
    """
    if not getattr(hand, 'useful', False):
        return 'none'

    gesture = getattr(hand, 'gesture', 'Unknown')

    if gesture == 'Unknown':
        return 'open_palm'

    if gesture in GESTURE_MAP:
        return GESTURE_MAP[gesture]

    return gesture.lower()


# ════════════════════════════════════════════════════════════════════════════════
# handness 修正 (用 pose 腕部坐标把检测框标定到左手/右手)
# ════════════════════════════════════════════════════════════════════════════════

def correct_handness_by_pose(
    hand_boxes: List[Tuple[int, int, int, int, int]],
    pose: Optional[np.ndarray],
) -> List[Tuple[int, int, int, int, int]]:
    """
    用 pose 腕部坐标修正 inference_det 返回的 handness。

    hand_boxes: [(x1, y1, x2, y2, handness), ...] — handness 可能不准。
    pose: yolov8-pose 17 关键点数组 (None 时直通)。

    返回：长度相同的列表，靠近左腕的框 → handness=0，靠近右腕 → 1。
    其余未匹配框保留原 handness。
    """
    if pose is None or not hand_boxes:
        return list(hand_boxes)

    wrist_xy = get_hand_wrist_xy(pose)
    if not wrist_xy:
        return list(hand_boxes)

    centers = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in hand_boxes]
    result: List[Tuple[int, int, int, int, int]] = []
    used = set()

    # 先修正：腕与框中心最近 → 对应 handness
    for h, (wx, wy) in wrist_xy.items():
        best_d = float('inf')
        best_i = -1
        for i, (cx, cy) in enumerate(centers):
            if i in used:
                continue
            d = (cx - wx) ** 2 + (cy - wy) ** 2
            if d < best_d:
                best_d = d
                best_i = i
        if best_i >= 0:
            b = hand_boxes[best_i]
            result.append((b[0], b[1], b[2], b[3], h))
            used.add(best_i)

    # 其余未匹配框：保留原值
    for i, b in enumerate(hand_boxes):
        if i not in used:
            result.append(b)

    return result


def estimate_handedness_from_landmarks(lm: np.ndarray) -> Optional[Tuple[int, float]]:
    """
    用手部 21 点关键点（标准 MediaPipe 拓扑：0=WRIST, 5=INDEX_MCP,
    9=MIDDLE_MCP, 17=PINKY_MCP）的几何特征判断左右手，替代/修正纯靠画面
    位置的猜测（后者一旦手越过身体中线、双手交叉、追踪丢失后在对侧
    重新捕获，就会判反——因为它跟解剖学左右手毫无关系）。

    做法：手掌纵轴 v_up = 腕→中指根，手掌横轴 v_across = 食指根→小指根，
    两者的 2D 叉积符号在手掌正面朝摄像头时能唯一确定左右手。

    不处理手背朝向摄像头的正反面区分——手掌朝镜头是绝大多数实际交互
    姿态，MIN_CROSS_MAGNITUDE 阈值本身会自然过滤掉侧对镜头、判断不
    可靠的帧，这是刻意的降级简化，不引入额外的正反面分类复杂度。

    Args:
        lm: 形如 (21, 2) 或 (21, >=2) 的关键点坐标数组（像素或归一化坐标均可，
            结果与坐标尺度无关）。

    Returns:
        (handness, confidence)：handness 0=左手, 1=右手；confidence 归一化到
        [0, 1]，|norm_cross| 越接近 CROSS_SATURATION 越可信。
        关键点数量不足、或手侧对镜头导致判断不可靠时返回 None。

        handness 的符号方向（norm_cross 为正对应左手还是右手）依赖摄像头
        镜像状态和图像坐标系方向，理论推导无法保证——已用 Rock5A 实机、
        明确伸出已知左/右手的真实样本标定过：norm_cross > 0 对应左手（0）。
    """
    if lm is None:
        return None
    arr = np.asarray(lm, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[0] < 21 or arr.shape[1] < 2:
        return None

    wrist, idx_mcp, mid_mcp, pinky_mcp = arr[0, :2], arr[5, :2], arr[9, :2], arr[17, :2]
    v_up = mid_mcp - wrist
    v_across = pinky_mcp - idx_mcp
    hand_scale = float(np.linalg.norm(v_up))
    if hand_scale < 1e-6:
        return None

    cross_z = float(v_up[0] * v_across[1] - v_up[1] * v_across[0])
    norm_cross = cross_z / (hand_scale ** 2)  # 尺度无关

    if abs(norm_cross) < MIN_CROSS_MAGNITUDE:
        return None

    handness = 0 if norm_cross > 0 else 1
    confidence = float(np.clip(abs(norm_cross) / CROSS_SATURATION, 0.0, 1.0))
    return handness, confidence