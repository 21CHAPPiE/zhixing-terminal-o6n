#!/usr/bin/env python3
"""
gesture_heartbeat.py — 手势 WS 广播去抖 + 心跳

策略：
- 任一手状态、主手或 control_enabled 变化时立即送一次 (edge)。
- 同一状态稳态下，最多每 heartbeat_s 秒送一次 (heartbeat)。
- 当双手都不活跃时不心跳。
"""

import logging
import time
from typing import Callable, Optional, Dict, Any

logger = logging.getLogger(__name__)


class GestureBroadcaster:

    def __init__(self,
                 send_fn: Optional[Callable[[str, Dict[str, Any]], None]] = None,
                 heartbeat_s: float = 0.1):
        self._send_fn = send_fn
        self._heartbeat_s = max(0.0, float(heartbeat_s))
        self._last_gesture: Optional[str] = None
        self._last_left_gesture: Optional[str] = None
        self._last_control_enabled: Optional[bool] = None
        self._last_is_active: Optional[bool] = None
        self._last_left_is_active: Optional[bool] = None
        self._last_x: float = 0.5
        self._last_y: float = 0.5
        self._last_left_x: float = 0.5
        self._last_left_y: float = 0.5
        self._last_combined: str = 'none'
        self._last_primary_hand: str = 'right'
        self._last_emit_ts: float = float('-inf')

    def _extract_key(self, payload: dict):
        right = payload.get('right', {})
        left = payload.get('left', {})
        combined = payload.get('combined', 'none')
        return (
            right.get('gesture', '无'),
            left.get('gesture', '无'),
            payload.get('control_enabled', False),
            right.get('is_active', False),
            left.get('is_active', False),
            round(right.get('x', 0.5), 3),
            round(right.get('y', 0.5), 3),
            round(left.get('x', 0.5), 3),
            round(left.get('y', 0.5), 3),
            combined,
            payload.get('primary_hand', 'right'),
        )

    def _mark(self, payload: dict, now: float):
        (gesture, left_gesture, control_enabled, is_active, left_is_active,
         x, y, lx, ly, combined, primary_hand) = self._extract_key(payload)
        self._last_gesture = gesture
        self._last_left_gesture = left_gesture
        self._last_control_enabled = control_enabled
        self._last_is_active = is_active
        self._last_left_is_active = left_is_active
        self._last_x = x
        self._last_y = y
        self._last_left_x = lx
        self._last_left_y = ly
        self._last_combined = combined
        self._last_primary_hand = primary_hand
        self._last_emit_ts = now

    def should_emit(self, payload: dict, now: Optional[float] = None) -> bool:
        if now is None:
            now = time.time()
        now = float(now)
        (gesture, left_gesture, control_enabled, is_active, left_is_active,
         x, y, lx, ly, combined, primary_hand) = self._extract_key(payload)

        if self._last_gesture is None:
            self._mark(payload, now)
            return True

        state_changed = (
            gesture != self._last_gesture
            or left_gesture != self._last_left_gesture
            or control_enabled != self._last_control_enabled
            or is_active != self._last_is_active
            or left_is_active != self._last_left_is_active
            or combined != self._last_combined
            or primary_hand != self._last_primary_hand
        )
        pos_changed = (
            abs(x - self._last_x) > 0.003
            or abs(y - self._last_y) > 0.003
            or abs(lx - self._last_left_x) > 0.003
            or abs(ly - self._last_left_y) > 0.003
        )

        # 双手模式需要连续坐标，保底维持约 30fps。
        if combined != 'none':
            if (state_changed
                    or pos_changed
                    or now - self._last_emit_ts >= 0.03):  # 双手模式: 33ms(~30fps)保底
                self._mark(payload, now)
                return True
            return False

        if state_changed or pos_changed:
            self._mark(payload, now)
            return True

        if is_active or left_is_active:
            if now - self._last_emit_ts >= self._heartbeat_s:
                self._mark(payload, now)
                return True
            return False

        return False

    def emit(self, topic: str, payload: dict, now: Optional[float] = None):
        if now is None:
            now = time.time()
        now = float(now)
        payload['timestamp'] = now

        if self._send_fn is not None:
            try:
                self._send_fn(topic, payload)
            except Exception as e:
                logger.debug(f"gesture broadcast failed: {e}")

        self._mark(payload, now)
