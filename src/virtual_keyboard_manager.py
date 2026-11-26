"""Best-effort virtual keyboard integration for the Rock5A Qt UI."""

from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional


logger = logging.getLogger(__name__)
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class VirtualKeyboardResult:
    success: bool
    backend: str
    message: str
    already_running: bool = False


class VirtualKeyboardManager:
    """Detect, start and stop one supported on-screen keyboard process."""

    COMMANDS = {
        "onboard": ("onboard",),
        "matchbox": ("matchbox-keyboard",),
        "wvkbd": ("wvkbd-mobintl", "wvkbd"),
    }
    VALID_PREFERENCES = {"auto", "onboard", "matchbox", "wvkbd", "disabled"}

    def __init__(
        self,
        preference: Optional[str] = None,
        *,
        which: Callable[[str], Optional[str]] = shutil.which,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        running_commands: Optional[Callable[[], set[str]]] = None,
        auto_install: Optional[bool] = None,
    ):
        value = (preference or os.getenv("VIRTUAL_KEYBOARD", "auto")).strip().lower()
        self.preference = value if value in self.VALID_PREFERENCES else "auto"
        self._which = which
        self._popen = popen
        self._running_commands = running_commands or self._default_running_commands
        self.auto_install = (
            os.getenv("VIRTUAL_KEYBOARD_AUTO_INSTALL", "true").lower()
            in {"1", "true", "yes", "on"}
            if auto_install is None else auto_install
        )
        self._process = None
        self._install_process = None
        self.backend = "disabled" if self.preference == "disabled" else "unavailable"
        self.command = ""
        self.session_type = self._detect_session_type()

    @staticmethod
    def _detect_session_type() -> str:
        declared = os.getenv("XDG_SESSION_TYPE", "").strip().lower()
        if declared in {"x11", "wayland"}:
            return declared
        if os.getenv("WAYLAND_DISPLAY"):
            return "wayland"
        if os.getenv("DISPLAY"):
            return "x11"
        return "headless"

    @staticmethod
    def qt_virtual_keyboard_available() -> bool:
        try:
            return importlib.util.find_spec("PyQt6.QtQuick") is not None
        except (ImportError, ModuleNotFoundError):
            return False

    def _candidate_backends(self) -> tuple[str, ...]:
        if self.preference != "auto":
            return (self.preference,)
        if self.session_type == "wayland":
            return ("wvkbd", "onboard", "matchbox")
        return ("onboard", "matchbox", "wvkbd")

    @staticmethod
    def _default_running_commands() -> set[str]:
        names: set[str] = set()
        if Path("/proc").is_dir():
            for comm in Path("/proc").glob("[0-9]*/comm"):
                try:
                    names.add(comm.read_text(encoding="utf-8").strip())
                except OSError:
                    continue
            return names
        try:
            import psutil
            names.update(
                str(process.info.get("name") or "")
                for process in psutil.process_iter(["name"])
            )
        except (ImportError, OSError):
            pass
        return names

    def detect(self) -> dict:
        detected = {}
        for backend, commands in self.COMMANDS.items():
            detected[backend] = next(
                (path for command in commands if (path := self._which(command))), ""
            )
        detected["qtvirtualkeyboard"] = self.qt_virtual_keyboard_available()
        return {
            "session_type": self.session_type,
            "preference": self.preference,
            "backends": detected,
        }

    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def is_installing(self) -> bool:
        return self._install_process is not None and self._install_process.poll() is None

    def _start_install(self) -> VirtualKeyboardResult:
        if self.is_installing():
            return VirtualKeyboardResult(True, "installing", "虚拟键盘正在安装", True)
        installer = REPOSITORY_ROOT / "scripts" / "install_rock5a_ui_dependencies.sh"
        if not installer.is_file():
            return VirtualKeyboardResult(False, "unavailable", f"安装脚本不存在: {installer}")
        command = [str(installer), "--keyboard-only"]
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            pkexec = self._which("pkexec")
            if not pkexec:
                return VirtualKeyboardResult(
                    False,
                    "unavailable",
                    "缺少虚拟键盘且当前用户不是 root；请安装 policykit-1 后重试",
                )
            command = [
                pkexec,
                "env",
                f"XDG_SESSION_TYPE={self.session_type}",
                *command,
            ]
        try:
            self._install_process = self._popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return VirtualKeyboardResult(False, "unavailable", f"启动虚拟键盘安装失败: {exc}")
        self.backend = "installing"
        if hasattr(self._install_process, "wait"):
            threading.Thread(target=self._finish_install, daemon=True).start()
        logger.info("未检测到虚拟键盘，已启动自动安装: session=%s", self.session_type)
        return VirtualKeyboardResult(
            True,
            "installing",
            "未检测到虚拟键盘，正在通过系统包管理器自动安装",
        )

    def _finish_install(self) -> None:
        process = self._install_process
        try:
            return_code = process.wait()
        except (AttributeError, OSError):
            return
        self._install_process = None
        if return_code != 0:
            self.backend = "unavailable"
            logger.error("虚拟键盘自动安装失败: exit_code=%s", return_code)
            return
        auto_install = self.auto_install
        self.auto_install = False
        try:
            result = self.open()
            if not result.success:
                logger.error("虚拟键盘安装完成但未检测到可执行程序: %s", result.message)
        finally:
            self.auto_install = auto_install

    def open(self) -> VirtualKeyboardResult:
        if self.preference == "disabled":
            return VirtualKeyboardResult(False, "disabled", "虚拟键盘已通过配置禁用")
        if self.is_running():
            return VirtualKeyboardResult(True, self.backend, "虚拟键盘已在运行", True)

        running = self._running_commands()
        for backend in self._candidate_backends():
            for command in self.COMMANDS[backend]:
                if command in running:
                    self.backend = backend
                    self.command = command
                    return VirtualKeyboardResult(
                        True, backend, f"检测到已运行的 {command}，不会重复启动", True
                    )

        for backend in self._candidate_backends():
            for command in self.COMMANDS[backend]:
                executable = self._which(command)
                if not executable:
                    continue
                try:
                    self._process = self._popen(
                        [executable],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except OSError as exc:
                    logger.warning("无法启动虚拟键盘 %s: %s", command, exc)
                    continue
                self.backend = backend
                self.command = command
                logger.info("虚拟键盘已启动: backend=%s command=%s", backend, command)
                return VirtualKeyboardResult(True, backend, f"已启动 {command}")

        if self.preference == "auto" and self.qt_virtual_keyboard_available():
            self.backend = "qtvirtualkeyboard"
            os.environ.setdefault("QT_IM_MODULE", "qtvirtualkeyboard")
            return VirtualKeyboardResult(
                True, self.backend, "Qt Virtual Keyboard 可用；文本输入时由 Qt 显示"
            )

        self.backend = "unavailable"
        if self.auto_install:
            return self._start_install()
        message = (
            "未找到虚拟键盘。X11 可安装 onboard 或 matchbox-keyboard；"
            "Wayland 可安装 wvkbd。"
        )
        return VirtualKeyboardResult(False, self.backend, message)

    def close(self) -> VirtualKeyboardResult:
        if self.is_running():
            try:
                self._process.terminate()
            except OSError as exc:
                return VirtualKeyboardResult(False, self.backend, f"关闭虚拟键盘失败: {exc}")
        self._process = None
        return VirtualKeyboardResult(True, self.backend, "虚拟键盘已关闭")

    # Compatibility for the old Rock5A password dialog while it is phased out.
    def start(self) -> bool:
        return self.open().success

    def stop(self) -> None:
        self.close()


__all__ = ["VirtualKeyboardManager", "VirtualKeyboardResult"]
