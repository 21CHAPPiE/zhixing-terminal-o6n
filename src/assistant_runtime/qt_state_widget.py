"""
Qt助手状态界面 - 独立StateViewModel和最小状态组件

不修改现有 pc_driver/gui_main.py，提供独立组件。
状态数据由Python TaskManager统一驱动，Qt不自行推断任务状态。

使用方式：
    from src.assistant_runtime.qt_state_widget import create_status_widget
    widget = create_status_widget(parent)
    widget.update_state(state_data)  # state_data来自TaskManager
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)

try:
    from PyQt6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
        QFrame, QProgressBar,
    )
    from PyQt6.QtCore import Qt, pyqtSignal, QObject, QTimer
    from PyQt6.QtGui import QFont
    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False
    logger.warning("PyQt6 not available, Qt state widget disabled")


# ── StateViewModel ────────────────────────────────────────

@dataclass
class AssistantState:
    """助手状态数据模型（由后端TaskManager驱动）"""
    state: str = "idle"  # idle/listening/understanding/confirming/executing/success/error/cancelled
    recognized_text: str = ""
    selected_object: str = ""
    pending_action: str = ""
    waiting_confirmation: bool = False
    task_progress: float = 0.0
    error_reason: str = ""
    ws_connected: bool = False
    camera_active: bool = False
    mic_active: bool = False
    model_loaded: bool = False
    can_undo: bool = False


class StateViewModel(QObject):
    """
    状态视图模型 - 桥接后端TaskManager和Qt界面
    Qt不自行推断任务状态，全部由外部update_state()驱动。
    """
    stateChanged = pyqtSignal(object)  # AssistantState

    def __init__(self, parent=None):
        if not PYQT_AVAILABLE:
            return
        super().__init__(parent)
        self._state = AssistantState()

    def update_state(self, **kwargs):
        """从后端更新状态"""
        if not PYQT_AVAILABLE:
            return
        for key, val in kwargs.items():
            if hasattr(self._state, key):
                setattr(self._state, key, val)
        self.stateChanged.emit(self._state)

    def get_state(self) -> AssistantState:
        return self._state


# ── 状态颜色映射 ──────────────────────────────────────────

STATE_COLORS = {
    "idle": "#93b8d4",
    "listening": "#59f3ff",
    "understanding": "#59f3ff",
    "confirming": "#ffdd00",
    "executing": "#ff8800",
    "success": "#00ff00",
    "error": "#ff0000",
    "cancelled": "#ff6666",
}

STATE_LABELS = {
    "idle": "空闲",
    "listening": "聆听中",
    "understanding": "理解中",
    "confirming": "等待确认",
    "executing": "执行中",
    "success": "成功",
    "error": "错误",
    "cancelled": "已取消",
}


# ── 最小状态组件 ──────────────────────────────────────────

class AssistantStatusWidget(QFrame):
    """助手状态显示组件 - 轻量级，不显著增加Rock5A负担"""

    def __init__(self, parent=None):
        if not PYQT_AVAILABLE:
            return
        super().__init__(parent)
        self._view_model = StateViewModel(self)
        self._init_ui()
        self._view_model.stateChanged.connect(self._on_state_changed)

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(4)

        # 标题
        title = QLabel("助手状态")
        title.setFont(QFont("Microsoft YaHei UI", 10, QFont.Weight.Bold))
        layout.addWidget(title)

        # 状态行
        state_row = QHBoxLayout()
        state_row.addWidget(QLabel("状态:"))
        self._state_label = QLabel("空闲")
        self._state_label.setFont(QFont("Microsoft YaHei UI", 9, QFont.Weight.Bold))
        state_row.addWidget(self._state_label)
        state_row.addStretch()
        layout.addLayout(state_row)

        # 识别文本
        self._text_label = QLabel("")
        self._text_label.setWordWrap(True)
        self._text_label.setStyleSheet("color: #93b8d4; font-size: 12px;")
        layout.addWidget(self._text_label)

        # 选中对象
        self._object_label = QLabel("")
        self._object_label.setStyleSheet("color: #59f3ff; font-size: 12px;")
        layout.addWidget(self._object_label)

        # 进度条
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setVisible(False)
        layout.addWidget(self._progress)

        # 错误
        self._error_label = QLabel("")
        self._error_label.setStyleSheet("color: #ff0000; font-size: 12px;")
        self._error_label.setVisible(False)
        layout.addWidget(self._error_label)

        # 按钮行
        btn_row = QHBoxLayout()
        self._cancel_btn = QPushButton("取消")
        self._cancel_btn.setEnabled(False)
        self._undo_btn = QPushButton("撤销")
        self._undo_btn.setEnabled(False)
        btn_row.addWidget(self._cancel_btn)
        btn_row.addWidget(self._undo_btn)
        layout.addLayout(btn_row)

        # 连接状态
        conn_row = QHBoxLayout()
        self._ws_label = QLabel("WebSocket: 未连接")
        self._ws_label.setStyleSheet("font-size: 11px; color: #5e7d97;")
        conn_row.addWidget(self._ws_label)
        conn_row.addStretch()
        self._hw_label = QLabel("📷✗ 🎤✗ 🤖✗")
        self._hw_label.setStyleSheet("font-size: 11px;")
        conn_row.addWidget(self._hw_label)
        layout.addLayout(conn_row)

        self.setStyleSheet("""
            QFrame { background: rgba(8,20,38,0.92); border: 1px solid #214b72; border-radius: 8px; }
            QLabel { color: #eaf7ff; }
            QPushButton { padding: 4px 12px; background: #214b72; color: #eaf7ff; border: none; border-radius: 4px; }
            QPushButton:disabled { opacity: 0.4; }
        """)

    def _on_state_changed(self, state: AssistantState):
        """状态变更回调"""
        color = STATE_COLORS.get(state.state, "#93b8d4")
        label = STATE_LABELS.get(state.state, state.state)
        self._state_label.setText(label)
        self._state_label.setStyleSheet(f"color: {color}; font-size: 14px; font-weight: bold;")

        self._text_label.setText(f"识别: {state.recognized_text}" if state.recognized_text else "")
        self._object_label.setText(f"选中: {state.selected_object}" if state.selected_object else "")

        self._progress.setVisible(state.task_progress > 0 and state.task_progress < 1.0)
        self._progress.setValue(int(state.task_progress * 100))

        self._error_label.setText(state.error_reason)
        self._error_label.setVisible(bool(state.error_reason))

        self._cancel_btn.setEnabled(state.state in ("listening", "understanding", "confirming", "executing"))
        self._undo_btn.setEnabled(state.can_undo)

        self._ws_label.setText(f"WebSocket: {'已连接' if state.ws_connected else '未连接'}")
        cam = "✓" if state.camera_active else "✗"
        mic = "✓" if state.mic_active else "✗"
        model = "✓" if state.model_loaded else "✗"
        self._hw_label.setText(f"📷{cam} 🎤{mic} 🤖{model}")

    def update_state(self, **kwargs):
        """外部调用更新状态"""
        self._view_model.update_state(**kwargs)

    def on_cancel(self, callback):
        self._cancel_btn.clicked.connect(callback)

    def on_undo(self, callback):
        self._undo_btn.clicked.connect(callback)


def create_status_widget(parent=None) -> Optional[AssistantStatusWidget]:
    """创建助手状态组件"""
    if not PYQT_AVAILABLE:
        logger.warning("PyQt6 not available, cannot create status widget")
        return None
    return AssistantStatusWidget(parent)
