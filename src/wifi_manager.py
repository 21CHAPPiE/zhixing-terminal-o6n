#!/usr/bin/env python3
"""NetworkManager WiFi operations used by the Rock5A smart terminal.

The module deliberately has no Qt dependency.  The GUI runs these blocking
operations in QThreads, while tests can inject a deterministic command runner.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    unavailable: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass(frozen=True)
class SavedConnection:
    name: str
    uuid: str
    ssid: str


@dataclass(frozen=True)
class WiFiNetwork:
    ssid: str
    signal: int = 0
    security: str = ""
    in_use: bool = False
    saved_name: str = ""
    saved_uuid: str = ""

    @property
    def secured(self) -> bool:
        value = self.security.strip().upper()
        return value not in ("", "--", "NONE", "OPEN")


@dataclass(frozen=True)
class WiFiScanResult:
    success: bool
    networks: Tuple[WiFiNetwork, ...] = ()
    message: str = ""
    available: bool = True


@dataclass(frozen=True)
class WiFiStatus:
    available: bool
    connected: bool = False
    device: str = ""
    state: str = ""
    connection_name: str = ""
    ssid: str = ""
    signal: int = 0
    ip_addresses: Tuple[str, ...] = ()
    message: str = ""


@dataclass(frozen=True)
class WiFiOperationResult:
    success: bool
    message: str
    requires_password: bool = False
    used_saved_connection: bool = False


CommandRunner = Callable[[Sequence[str], float], CommandResult]


def split_nmcli_fields(line: str, delimiter: str = ":") -> list[str]:
    """Split one terse nmcli row, honoring backslash-escaped delimiters."""
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for char in line.rstrip("\r\n"):
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == delimiter:
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def _first_nonempty_line(value: str) -> str:
    for line in value.splitlines():
        line = line.strip()
        if line:
            return line
    return ""


def _nmcli_scalar(value: str) -> str:
    """Decode one nmcli scalar while preserving literal colons in an SSID."""
    line = _first_nonempty_line(value)
    return ":".join(split_nmcli_fields(line)) if line else ""


def _safe_signal(value: str) -> int:
    try:
        return max(0, min(100, int(value.strip())))
    except (TypeError, ValueError):
        return 0


def _is_wifi_type(value: str) -> bool:
    return value.strip().lower() in {
        "wifi", "wireless", "802-11-wireless", "802.11 wireless"
    }


def _is_connected_state(value: str) -> bool:
    return value.strip().lower().startswith("connected")


def friendly_nmcli_error(stdout: str, stderr: str) -> str:
    raw = (stderr or stdout or "NetworkManager 操作失败").strip()
    lowered = raw.lower()
    if "networkmanager is not running" in lowered:
        return "NetworkManager 未运行"
    if "not found" in lowered and "nmcli" in lowered:
        return "系统未安装 nmcli"
    if "secrets were required" in lowered or "no secrets" in lowered:
        return "需要 WiFi 密码，或已保存的密码已经失效"
    if "incorrect password" in lowered or "wrong password" in lowered:
        return "WiFi 密码错误"
    if "no network with ssid" in lowered:
        return "未找到该 WiFi，请刷新后重试"
    if "not authorized" in lowered or "permission denied" in lowered:
        return "当前用户没有管理网络的权限"
    if "unavailable" in lowered or "wifi is disabled" in lowered:
        return "WiFi 设备不可用或无线功能已关闭"
    if "timeout" in lowered or "timed out" in lowered:
        return "网络操作超时"
    return raw.splitlines()[0][:180]


class WiFiManager:
    def __init__(
        self,
        runner: Optional[CommandRunner] = None,
        nmcli_path: Optional[str] = None,
    ):
        self._runner = runner or self._default_runner
        if nmcli_path is not None:
            self.nmcli_path = nmcli_path
        elif runner is not None:
            self.nmcli_path = "nmcli"
        else:
            self.nmcli_path = shutil.which("nmcli") or ""

    @staticmethod
    def _default_runner(command: Sequence[str], timeout: float) -> CommandResult:
        env = os.environ.copy()
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        try:
            completed = subprocess.run(
                list(command),
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                check=False,
            )
            return CommandResult(
                completed.returncode,
                completed.stdout or "",
                completed.stderr or "",
            )
        except subprocess.TimeoutExpired as exc:
            return CommandResult(
                -1,
                exc.stdout or "",
                exc.stderr or "命令超时",
                timed_out=True,
            )
        except FileNotFoundError:
            return CommandResult(-1, stderr="系统未安装 nmcli", unavailable=True)
        except OSError as exc:
            return CommandResult(-1, stderr=str(exc), unavailable=True)

    def _run(self, args: Sequence[str], timeout: float = 15.0) -> CommandResult:
        if not self.nmcli_path:
            return CommandResult(-1, stderr="系统未安装 nmcli", unavailable=True)
        return self._runner([self.nmcli_path, *args], timeout)

    def list_saved_connections(self) -> Tuple[SavedConnection, ...]:
        result = self._run([
            "-t", "-e", "yes", "-f", "NAME,UUID,TYPE",
            "connection", "show",
        ])
        if not result.ok:
            return ()

        saved: list[SavedConnection] = []
        for line in result.stdout.splitlines():
            fields = split_nmcli_fields(line)
            if len(fields) < 3 or not _is_wifi_type(fields[2]):
                continue
            name, uuid = fields[0].strip(), fields[1].strip()
            if not uuid:
                continue
            ssid_result = self._run([
                "-e", "yes", "-g", "802-11-wireless.ssid",
                "connection", "show", "uuid", uuid,
            ])
            ssid = _nmcli_scalar(ssid_result.stdout) if ssid_result.ok else ""
            saved.append(SavedConnection(name=name, uuid=uuid, ssid=ssid or name))
        return tuple(saved)

    def scan_networks(self, rescan: bool = True) -> WiFiScanResult:
        result = self._run([
            "-t", "-e", "yes", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
            "device", "wifi", "list", "--rescan", "yes" if rescan else "no",
        ], timeout=20.0)
        if not result.ok:
            message = friendly_nmcli_error(result.stdout, result.stderr)
            unavailable = result.unavailable or "NetworkManager 未运行" in message
            return WiFiScanResult(False, message=message, available=not unavailable)

        saved_by_ssid = {
            profile.ssid: profile for profile in self.list_saved_connections()
            if profile.ssid
        }
        by_ssid: dict[str, WiFiNetwork] = {}
        for line in result.stdout.splitlines():
            fields = split_nmcli_fields(line)
            if len(fields) < 2:
                continue
            in_use = fields[0].strip() == "*"
            ssid = fields[1].strip()
            if not ssid:
                continue
            signal = _safe_signal(fields[2] if len(fields) > 2 else "0")
            security = fields[3].strip() if len(fields) > 3 else ""
            if security.upper() in ("--", "NONE", "OPEN"):
                security = ""
            profile = saved_by_ssid.get(ssid)
            network = WiFiNetwork(
                ssid=ssid,
                signal=signal,
                security=security,
                in_use=in_use,
                saved_name=profile.name if profile else "",
                saved_uuid=profile.uuid if profile else "",
            )
            previous = by_ssid.get(ssid)
            if previous is None or network.in_use or network.signal > previous.signal:
                by_ssid[ssid] = network

        networks = tuple(sorted(
            by_ssid.values(),
            key=lambda item: (not item.in_use, -item.signal, item.ssid.casefold()),
        ))
        message = f"找到 {len(networks)} 个网络" if networks else "未扫描到可见 WiFi"
        return WiFiScanResult(True, networks=networks, message=message)

    def get_status(self) -> WiFiStatus:
        result = self._run([
            "-t", "-e", "yes", "-f", "DEVICE,TYPE,STATE,CONNECTION",
            "device", "status",
        ])
        if not result.ok:
            message = friendly_nmcli_error(result.stdout, result.stderr)
            return WiFiStatus(
                available=False,
                message=message,
            )

        wifi_rows: list[list[str]] = []
        for line in result.stdout.splitlines():
            fields = split_nmcli_fields(line)
            if len(fields) >= 3 and _is_wifi_type(fields[1]):
                wifi_rows.append(fields)

        if not wifi_rows:
            return WiFiStatus(
                available=False,
                message="未检测到由 NetworkManager 管理的 WiFi 设备",
            )

        row = next((item for item in wifi_rows if _is_connected_state(item[2])), wifi_rows[0])
        device = row[0].strip()
        state = row[2].strip()
        connection_name = row[3].strip() if len(row) > 3 and row[3].strip() != "--" else ""
        connected = _is_connected_state(state)
        if not connected:
            return WiFiStatus(
                available=True,
                connected=False,
                device=device,
                state=state,
                message="WiFi 未连接",
            )

        ssid = connection_name
        active_result = self._run([
            "-t", "-e", "yes", "-f", "IN-USE,SSID,SIGNAL",
            "device", "wifi", "list", "ifname", device, "--rescan", "no",
        ])
        signal = 0
        if active_result.ok:
            for line in active_result.stdout.splitlines():
                fields = split_nmcli_fields(line)
                if len(fields) >= 2 and fields[0].strip() == "*":
                    ssid = fields[1].strip() or ssid
                    signal = _safe_signal(fields[2] if len(fields) > 2 else "0")
                    break

        ip_result = self._run([
            "-g", "IP4.ADDRESS", "device", "show", device,
        ])
        addresses = tuple(
            line.strip() for line in ip_result.stdout.splitlines() if line.strip()
        ) if ip_result.ok else ()

        return WiFiStatus(
            available=True,
            connected=True,
            device=device,
            state=state,
            connection_name=connection_name,
            ssid=ssid,
            signal=signal,
            ip_addresses=addresses,
            message="WiFi 已连接",
        )

    def _saved_for_network(self, network: WiFiNetwork) -> Optional[SavedConnection]:
        if network.saved_uuid:
            return SavedConnection(
                name=network.saved_name or network.ssid,
                uuid=network.saved_uuid,
                ssid=network.ssid,
            )
        return next(
            (item for item in self.list_saved_connections() if item.ssid == network.ssid),
            None,
        )

    @staticmethod
    def _error_requires_password(result: CommandResult) -> bool:
        value = f"{result.stdout}\n{result.stderr}".lower()
        return any(token in value for token in (
            "secrets were required", "no secrets", "password", "802-11-wireless-security",
        ))

    def connect(
        self,
        network: WiFiNetwork,
        password: Optional[str] = None,
        prefer_saved: bool = True,
    ) -> WiFiOperationResult:
        if not self.nmcli_path:
            return WiFiOperationResult(False, "系统未安装 nmcli")

        saved = self._saved_for_network(network) if prefer_saved else None
        if saved is not None and password is None:
            saved_result = self._run([
                "connection", "up", "uuid", saved.uuid,
            ], timeout=25.0)
            if saved_result.ok:
                return WiFiOperationResult(
                    True,
                    f"已通过保存的配置连接 {network.ssid}",
                    used_saved_connection=True,
                )
            if network.secured and self._error_requires_password(saved_result):
                return WiFiOperationResult(
                    False,
                    "已保存的密码不可用，请重新输入",
                    requires_password=True,
                    used_saved_connection=True,
                )
            if network.secured:
                return WiFiOperationResult(
                    False,
                    friendly_nmcli_error(saved_result.stdout, saved_result.stderr),
                    used_saved_connection=True,
                )

        if network.secured and password is None:
            return WiFiOperationResult(False, "请输入 WiFi 密码", requires_password=True)
        if network.secured and password == "":
            return WiFiOperationResult(False, "密码不能为空", requires_password=True)

        command = ["device", "wifi", "connect", network.ssid]
        if network.secured:
            command.extend(["password", password or ""])
        result = self._run(command, timeout=30.0)
        if result.ok:
            return WiFiOperationResult(True, f"已连接到 {network.ssid}")
        return WiFiOperationResult(
            False,
            friendly_nmcli_error(result.stdout, result.stderr),
            requires_password=network.secured and self._error_requires_password(result),
        )

    def disconnect(self, device: str = "") -> WiFiOperationResult:
        if not self.nmcli_path:
            return WiFiOperationResult(False, "系统未安装 nmcli")
        if not device:
            status = self.get_status()
            if not status.available:
                return WiFiOperationResult(False, status.message)
            if not status.connected:
                return WiFiOperationResult(True, "WiFi 当前未连接")
            device = status.device

        result = self._run(["device", "disconnect", device], timeout=20.0)
        if result.ok:
            return WiFiOperationResult(True, f"已断开设备 {device}")
        return WiFiOperationResult(
            False,
            friendly_nmcli_error(result.stdout, result.stderr),
        )


__all__ = [
    "CommandResult",
    "SavedConnection",
    "WiFiManager",
    "WiFiNetwork",
    "WiFiOperationResult",
    "WiFiScanResult",
    "WiFiStatus",
    "friendly_nmcli_error",
    "split_nmcli_fields",
]
