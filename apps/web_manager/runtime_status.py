"""Read-only host status collection for the Rock5A web terminal."""

from __future__ import annotations

import socket
import time
from pathlib import Path
from urllib.parse import urlsplit


def available(value, **extra) -> dict:
    return {"available": True, "value": value, **extra}


def unavailable(reason: str) -> dict:
    return {"available": False, "value": None, "reason": reason}


def tcp_ready(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme in {"https", "wss"} else 80)
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


class RuntimeStatusProvider:
    """Collect inexpensive metrics without initializing any hardware service."""

    @staticmethod
    def _psutil():
        try:
            import psutil

            return psutil
        except ImportError:
            return None

    @staticmethod
    def _cpu(psutil) -> dict:
        if psutil is None:
            return unavailable("psutil_not_installed")
        try:
            return available(float(psutil.cpu_percent(interval=None)), unit="percent")
        except Exception as exc:
            return unavailable(f"read_failed:{type(exc).__name__}")

    @staticmethod
    def _memory(psutil) -> dict:
        if psutil is not None:
            try:
                memory = psutil.virtual_memory()
                return available(
                    {
                        "used_bytes": int(memory.used),
                        "available_bytes": int(memory.available),
                        "total_bytes": int(memory.total),
                        "percent": float(memory.percent),
                    }
                )
            except Exception:
                pass
        try:
            values = {}
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                key, raw = line.split(":", 1)
                values[key] = int(raw.strip().split()[0]) * 1024
            total = values["MemTotal"]
            free = values["MemAvailable"]
            return available(
                {
                    "used_bytes": total - free,
                    "available_bytes": free,
                    "total_bytes": total,
                    "percent": round((total - free) * 100.0 / total, 1),
                }
            )
        except (OSError, KeyError, ValueError, ZeroDivisionError):
            return unavailable("memory_metrics_unavailable")

    @staticmethod
    def _uptime(psutil) -> dict:
        try:
            if psutil is not None:
                seconds = max(0.0, time.time() - float(psutil.boot_time()))
            else:
                seconds = float(
                    Path("/proc/uptime").read_text(encoding="ascii").split()[0]
                )
            return available(int(seconds), unit="seconds")
        except (OSError, ValueError, IndexError):
            return unavailable("uptime_unavailable")

    @staticmethod
    def _temperature() -> dict:
        candidates = (
            Path("/sys/class/thermal/thermal_zone0/temp"),
            Path("/sys/devices/virtual/thermal/thermal_zone0/temp"),
        )
        for path in candidates:
            try:
                raw = float(path.read_text(encoding="ascii").strip())
                celsius = raw / 1000.0 if raw > 200 else raw
                return available(round(celsius, 1), unit="celsius")
            except (OSError, ValueError):
                continue
        return unavailable("temperature_sensor_unavailable")

    @staticmethod
    def _devices(audio_ready: bool) -> dict:
        """Local evidence for the O6N runtime devices (no runtime status channel needed).

        gesture: the runtime's gesture debug server (127.0.0.1:8781) only exists while the
        gesture pipeline runs; camera: a V4L2 node plus that pipeline; microphone: the
        ReSpeaker ALSA card plus the runtime audio WebSocket."""
        gesture_up = tcp_ready("http://127.0.0.1:8781")
        has_video = any(Path("/dev").glob("video[0-9]*"))
        try:
            cards = Path("/proc/asound/cards").read_text(encoding="utf-8", errors="replace")
        except OSError:
            cards = ""
        has_mic = "C48K2Ch" in cards or "reSpeaker" in cards or "ReSpeaker" in cards
        return {
            "camera": available("在线") if has_video and gesture_up else unavailable("camera_not_running"),
            "microphone": available("在线") if has_mic and audio_ready else unavailable("microphone_not_running"),
            "gesture": available("运行中") if gesture_up else unavailable("gesture_not_running"),
        }

    @staticmethod
    def _wired_ip(psutil) -> str:
        if psutil is None:
            return ""
        try:
            for name, addrs in psutil.net_if_addrs().items():
                if name == "lo" or name.startswith(("docker", "veth", "br-")):
                    continue
                for addr in addrs:
                    if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                        return addr.address
        except Exception:
            pass
        return ""

    def collect(self, settings, wifi_manager) -> dict:
        psutil = self._psutil()
        try:
            wifi = wifi_manager.get_status()
            network = {
                "available": bool(wifi.available),
                "connected": bool(wifi.connected),
                "ssid": wifi.ssid or None,
                "ip_addresses": list(wifi.ip_addresses),
                "message": wifi.message,
            }
        except Exception as exc:
            network = {
                "available": False,
                "connected": False,
                "ssid": None,
                "ip_addresses": [],
                "reason": f"read_failed:{type(exc).__name__}",
            }
        if not network.get("connected"):
            wired = self._wired_ip(psutil)
            if wired:
                network.update({"connected": True, "ip": wired, "ip_addresses": [wired], "message": "有线网络"})
        audio_ready = tcp_ready(settings.audio_ws_url)
        return {
            "cpu": self._cpu(psutil),
            "memory": self._memory(psutil),
            "uptime": self._uptime(psutil),
            "temperature": self._temperature(),
            **self._devices(audio_ready),
            "websocket": {
                "available": True,
                "control": tcp_ready(settings.control_ws_url),
                "audio": audio_ready,
            },
            "network": network,
            "timestamp": time.time(),
        }
