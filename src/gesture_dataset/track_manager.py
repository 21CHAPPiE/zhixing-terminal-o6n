#!/usr/bin/env python3
"""
track_manager.py — 采集专用轻量稳定轨迹管理器。

独立于生产 HandTracker，最多维护两条手部轨迹。
通过腕部距离、框中心距离和 IoU 做穷举匹配，
handedness 仅作为辅助信息，不作为唯一匹配条件。
"""

from __future__ import annotations
from typing import List, Optional, Tuple
from itertools import combinations, permutations
import numpy as np

from .schema import (
    DetectedHand,
    TrackedHand,
    CollectorConfig,
    DEFAULT_CONFIG,
)


def _bbox_iou(b1: Tuple, b2: Tuple) -> float:
    """两轴对齐矩形 IoU。"""
    ix1 = max(b1[0], b2[0]); iy1 = max(b1[1], b2[1])
    ix2 = min(b1[2], b2[2]); iy2 = min(b1[3], b2[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    a1 = max(0, b1[2] - b1[0]) * max(0, b1[3] - b1[1])
    a2 = max(0, b2[2] - b2[0]) * max(0, b2[3] - b2[1])
    union = a1 + a2 - inter
    return inter / union if union > 0 else 0.0


class _Track:
    """单条手部轨迹。"""
    __slots__ = ("track_id", "last_wrist", "last_bbox", "last_cx", "last_cy",
                 "prev_wrist", "prev_cx", "prev_cy", "lost_count", "active")

    def __init__(self, track_id: int):
        self.track_id = track_id
        self.last_wrist: Optional[Tuple[float, float]] = None
        self.last_bbox: Optional[Tuple] = None
        self.last_cx: float = 0.0
        self.last_cy: float = 0.0
        self.prev_wrist: Optional[Tuple[float, float]] = None
        self.prev_cx: Optional[float] = None
        self.prev_cy: Optional[float] = None
        self.lost_count: int = 0
        self.active: bool = True


class TrackManager:
    """
    采集专用稳定轨迹管理器。

    - 最多维护 2 条轨迹
    - track_id 一旦分配不会因 handedness 变化而改变
    - 通过腕部距离 + 框中心距离 + IoU 穷举匹配
    - 允许短暂丢失 max_lost_frames 帧
    - 匹配歧义时标记 ambiguous
    """

    def __init__(self, config: CollectorConfig = DEFAULT_CONFIG,
                 frame_w: int = 1280, frame_h: int = 720):
        self.cfg = config
        self.frame_w = float(frame_w)
        self.frame_h = float(frame_h)
        self._tracks: List[_Track] = []
        self._next_id = 0
        # 帧号，用于判断是否有数据
        self._frame_idx = 0

    def reset(self):
        """重置所有轨迹。"""
        self._tracks.clear()
        self._next_id = 0
        self._frame_idx = 0

    def _new_track(self) -> _Track:
        t = _Track(self._next_id)
        self._next_id += 1
        self._tracks.append(t)
        return t

    def _normalize_dist(self, p1: Tuple, p2: Tuple) -> float:
        """归一化二维距离（0~1）。"""
        dx = (p1[0] - p2[0]) / self.frame_w
        dy = (p1[1] - p2[1]) / self.frame_h
        return float(np.sqrt(dx * dx + dy * dy))

    def _match_cost(self, track: _Track, hand: DetectedHand) -> float:
        """计算 track 与检测手之间的匹配成本（越小越匹配）。"""
        w_dist = 1.0
        c_dist = 1.0
        iou_val = 0.0

        if track.last_wrist is not None:
            predicted_wrist = track.last_wrist
            if track.prev_wrist is not None:
                predicted_wrist = (
                    track.last_wrist[0] + track.last_wrist[0] - track.prev_wrist[0],
                    track.last_wrist[1] + track.last_wrist[1] - track.prev_wrist[1])
            w_dist = self._normalize_dist(predicted_wrist, hand.wrist)
        if track.last_bbox is not None:
            predicted_center = (track.last_cx, track.last_cy)
            predicted_bbox = track.last_bbox
            if track.prev_cx is not None and track.prev_cy is not None:
                dx = track.last_cx - track.prev_cx
                dy = track.last_cy - track.prev_cy
                predicted_center = (track.last_cx + dx, track.last_cy + dy)
                predicted_bbox = (
                    track.last_bbox[0] + dx, track.last_bbox[1] + dy,
                    track.last_bbox[2] + dx, track.last_bbox[3] + dy)
            c_dist = self._normalize_dist(
                predicted_center, (hand.cx, hand.cy))
            iou_val = _bbox_iou(predicted_bbox, hand.bbox)

        cost = (self.cfg.track_wrist_weight * w_dist
                + self.cfg.track_bbox_center_weight * c_dist
                + self.cfg.track_iou_weight * (1.0 - iou_val))
        return cost

    def update(self, detected: List[DetectedHand]) -> List[TrackedHand]:
        """
        输入当前帧检测到的手列表，返回每只手对应的 TrackedHand。

        返回列表长度 == len(detected)，每个元素包含 stable_track_id。
        """
        self._frame_idx += 1
        detected = list(detected[:2])
        results: List[TrackedHand] = []

        # 增加已丢失轨迹的 lost_count
        for t in self._tracks:
            t.lost_count += 1

        # 移除超过最大丢失帧数的轨迹
        self._tracks = [t for t in self._tracks if t.lost_count <= self.cfg.track_max_lost]

        # 无已有轨迹 → 为每个检测到的手新建轨迹
        if not self._tracks:
            for hand in detected[:2]:
                t = self._new_track()
                self._update_track(t, hand)
                results.append(self._make_tracked(t, hand, ambiguous=False))
            return results

        # 有已有轨迹 → 穷举匹配
        n_tracks = len(self._tracks)
        n_hands = len(detected)

        if n_hands == 0:
            # 无检测到手，所有轨迹继续丢失
            return []

        # 计算成本矩阵 [n_tracks, n_hands]
        costs = np.full((n_tracks, n_hands), 1e6, dtype=np.float64)
        for i, track in enumerate(self._tracks):
            for j, hand in enumerate(detected):
                # 仅匹配活跃或丢失不超过阈值的轨迹
                if track.lost_count > self.cfg.track_max_lost:
                    continue
                costs[i, j] = self._match_cost(track, hand)

        # 同时穷举轨迹子集和检测排列；否则 2 tracks / 1 detection 时
        # 只能尝试第一条轨迹，导致仍可见的第二只手被错误换 ID。
        best_pairs = []
        best_cost = float("inf")
        assignments = []
        max_pairs = min(n_tracks, n_hands)
        for track_indices in combinations(range(n_tracks), max_pairs):
            for hand_indices in permutations(range(n_hands), max_pairs):
                pairs = list(zip(track_indices, hand_indices))
                total = sum(costs[i, j] for i, j in pairs)
                assignments.append((total, pairs))
                if total < best_cost:
                    best_cost = total
                    best_pairs = pairs

        # 检查 ambiguous：如果有另一种匹配组合成本接近最优
        assignments.sort(key=lambda item: item[0])
        ambiguous = (len(assignments) > 1 and
                     assignments[1][0] - assignments[0][0] <
                     self.cfg.track_ambiguous_threshold)

        # 应用最优匹配
        matched_tracks = set()
        matched_hands = set()
        for k, j in best_pairs:
            c = costs[k, j]
            if c <= self.cfg.track_max_match_distance:
                track = self._tracks[k]
                hand = detected[j]
                self._update_track(track, hand)
                results.append(self._make_tracked(track, hand, ambiguous=ambiguous))
                matched_tracks.add(k)
                matched_hands.add(j)

        # 未匹配的手 → 新建轨迹
        for j, hand in enumerate(detected):
            if j not in matched_hands and len(self._tracks) < 2:
                t = self._new_track()
                self._update_track(t, hand)
                results.append(self._make_tracked(t, hand, ambiguous=False))

        # 未匹配的活跃轨迹 → 标记为丢失
        for k, track in enumerate(self._tracks):
            if k not in matched_tracks:
                # lost_count 已在开头 +1，保持
                pass

        # 按检测顺序返回。
        ordered = []
        used = set()
        for hand in detected:
            found = False
            for i, r in enumerate(results):
                if i in used:
                    continue
                # 匹配 landmarks 引用
                if r.landmarks is hand.landmarks:
                    ordered.append(r)
                    used.add(i)
                    found = True
                    break
            if not found:
                # 不应发生
                pass
        return ordered if ordered else results

    def _check_ambiguous(self, costs: np.ndarray, n_tracks: int,
                         n_hands: int, best_cost: float) -> bool:
        """检查是否存在另一种匹配组合成本接近最优 → ambiguous。"""
        if n_tracks < 2 or n_hands < 2:
            return False
        from itertools import permutations
        max_pairs = min(n_tracks, n_hands)
        costs_list = []
        for perm in permutations(range(n_hands), max_pairs):
            total = sum(costs[k, perm[k]] for k in range(max_pairs))
            costs_list.append(total)
        costs_list.sort()
        if len(costs_list) >= 2:
            diff = costs_list[1] - costs_list[0]
            if diff < self.cfg.track_ambiguous_threshold:
                return True
        return False

    def _update_track(self, track: _Track, hand: DetectedHand):
        track.prev_wrist = track.last_wrist
        track.prev_cx = track.last_cx if track.last_wrist is not None else None
        track.prev_cy = track.last_cy if track.last_wrist is not None else None
        track.last_wrist = hand.wrist
        track.last_bbox = hand.bbox
        track.last_cx = hand.cx
        track.last_cy = hand.cy
        track.lost_count = 0
        track.active = True

    def _make_tracked(self, track: _Track, hand: DetectedHand,
                      ambiguous: bool) -> TrackedHand:
        return TrackedHand(
            stable_track_id=track.track_id,
            detected_handedness=hand.detected_handedness,
            handedness_confidence=hand.handedness_confidence,
            handedness_source=hand.handedness_source,
            landmarks=hand.landmarks,
            scores=hand.scores,
            bbox=hand.bbox,
            wrist=hand.wrist,
            cx=hand.cx,
            cy=hand.cy,
            lost_count=track.lost_count,
            ambiguous=ambiguous,
            valid=True,
            frame_id=hand.frame_id,
            timestamp_monotonic=hand.timestamp_monotonic,
        )

    def get_active_track_ids(self) -> List[int]:
        """返回当前活跃（lost_count == 0）的 track_id 列表。"""
        return [t.track_id for t in self._tracks if t.lost_count == 0]

    def get_all_track_ids(self) -> List[int]:
        """返回所有未过期的 track_id。"""
        return [t.track_id for t in self._tracks]
