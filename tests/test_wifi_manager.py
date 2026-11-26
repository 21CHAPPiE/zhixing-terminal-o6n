import os
import json
import socket
import sys
import time

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wifi_manager import (  # noqa: E402
    CommandResult,
    WiFiManager,
    WiFiNetwork,
    friendly_nmcli_error,
    split_nmcli_fields,
)


class SequenceRunner:
    """Deterministic nmcli replacement; never invokes a host command."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, command, timeout):
        self.calls.append((list(command), timeout))
        if not self.results:
            raise AssertionError(f"unexpected command: {command}")
        return self.results.pop(0)


def manager_with(*results):
    runner = SequenceRunner(*results)
    return WiFiManager(runner=runner), runner


def test_split_nmcli_fields_honors_escaped_colons_and_backslashes():
    assert split_nmcli_fields(r"Cafe\:East:75:WPA2") == ["Cafe:East", "75", "WPA2"]
    assert split_nmcli_fields(r"A\\B:uuid:wifi") == [r"A\B", "uuid", "wifi"]


def test_scan_deduplicates_access_points_and_annotates_saved_profile():
    manager, runner = manager_with(
        CommandResult(
            0,
            "*:Office\\:5G:72:WPA2\n"
            ":Guest:61:--\n"
            ":Office\\:5G:20:WPA2\n",
        ),
        CommandResult(0, "Office profile:uuid-office:802-11-wireless\n"),
        CommandResult(0, "Office\\:5G\n"),
    )

    result = manager.scan_networks()

    assert result.success is True
    assert [item.ssid for item in result.networks] == ["Office:5G", "Guest"]
    office, guest = result.networks
    assert office.in_use is True
    assert office.signal == 72
    assert office.secured is True
    assert office.saved_uuid == "uuid-office"
    assert guest.secured is False
    assert runner.calls[0][0][-3:] == ["list", "--rescan", "yes"]


def test_scan_reports_nmcli_unavailable_without_using_real_host():
    manager = WiFiManager(nmcli_path="")

    result = manager.scan_networks()

    assert result.success is False
    assert result.available is False
    assert "nmcli" in result.message


def test_secured_network_requests_password_before_connect_command():
    manager, runner = manager_with()

    result = manager.connect(
        WiFiNetwork(ssid="Secure", security="WPA2"),
        prefer_saved=False,
    )

    assert result.success is False
    assert result.requires_password is True
    assert runner.calls == []


def test_saved_connection_is_activated_by_uuid_without_password_prompt():
    manager, runner = manager_with(CommandResult(0, "activated\n"))
    network = WiFiNetwork(
        ssid="Office",
        security="WPA2",
        saved_name="Office profile",
        saved_uuid="uuid-office",
    )

    result = manager.connect(network)

    assert result.success is True
    assert result.used_saved_connection is True
    assert runner.calls[0][0] == [
        "nmcli", "connection", "up", "uuid", "uuid-office"
    ]


def test_expired_saved_secret_prompts_for_a_new_password():
    manager, _runner = manager_with(
        CommandResult(10, stderr="Secrets were required, but not provided")
    )
    network = WiFiNetwork(
        ssid="Office",
        security="WPA2",
        saved_uuid="uuid-office",
    )

    result = manager.connect(network)

    assert result.success is False
    assert result.requires_password is True
    assert result.used_saved_connection is True


def test_password_is_passed_as_one_argument_and_never_through_a_shell():
    manager, runner = manager_with(CommandResult(0, "connected\n"))
    password = "a b;$unsafe"

    result = manager.connect(
        WiFiNetwork(ssid="Secure WiFi", security="WPA2"),
        password=password,
        prefer_saved=False,
    )

    assert result.success is True
    assert runner.calls[0][0] == [
        "nmcli",
        "device",
        "wifi",
        "connect",
        "Secure WiFi",
        "password",
        password,
    ]


def test_open_network_connects_without_password_argument():
    manager, runner = manager_with(CommandResult(0, "connected\n"))

    result = manager.connect(
        WiFiNetwork(ssid="Guest", security=""),
        prefer_saved=False,
    )

    assert result.success is True
    assert runner.calls[0][0] == [
        "nmcli", "device", "wifi", "connect", "Guest"
    ]


def test_status_uses_active_ssid_and_reports_real_ip_addresses():
    manager, _runner = manager_with(
        CommandResult(0, "wlan0:wifi:connected:Office profile\neth0:ethernet:disconnected:--\n"),
        CommandResult(0, ":Guest\n*:Office\\:5G\n"),
        CommandResult(0, "192.168.1.24/24\n10.0.0.5/8\n"),
    )

    status = manager.get_status()

    assert status.available is True
    assert status.connected is True
    assert status.device == "wlan0"
    assert status.connection_name == "Office profile"
    assert status.ssid == "Office:5G"
    assert status.ip_addresses == ("192.168.1.24/24", "10.0.0.5/8")


def test_disconnect_uses_selected_wifi_device():
    manager, runner = manager_with(CommandResult(0, "disconnected\n"))

    result = manager.disconnect("wlan0")

    assert result.success is True
    assert runner.calls[0][0] == ["nmcli", "device", "disconnect", "wlan0"]


def test_friendly_errors_cover_common_networkmanager_failures():
    assert friendly_nmcli_error("", "NetworkManager is not running") == "NetworkManager 未运行"
    assert "密码" in friendly_nmcli_error("", "Secrets were required")
    assert friendly_nmcli_error("", "connection timed out") == "网络操作超时"


def _qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_qt_task_slot_is_released_before_connection_callback_retries():
    app = _qt_app()
    from rock5a_gui import WiFiPage

    class InertManager:
        def get_status(self):
            from wifi_manager import WiFiStatus

            return WiFiStatus(available=True, device="wlan0", state="disconnected")

        def scan_networks(self):
            from wifi_manager import WiFiScanResult

            return WiFiScanResult(True, message="scan complete")

    page = WiFiPage(manager=InertManager())
    observed = []

    def first_finished(value):
        observed.append(value)
        assert page._start_task("operation", lambda: "second", observed.append)

    assert page._start_task("operation", lambda: "first", first_finished)
    deadline = time.time() + 2.0
    while len(observed) < 2 and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    page.shutdown()
    assert observed == ["first", "second"]


def test_password_dialog_automatically_shows_builtin_keyboard_as_fallback(monkeypatch):
    app = _qt_app()
    from rock5a_gui import SystemKeyboardLauncher, WiFiPasswordDialog

    monkeypatch.setattr(SystemKeyboardLauncher, "start", lambda self: False)
    dialog = WiFiPasswordDialog("Test WiFi")
    dialog.show()
    deadline = time.time() + 0.5
    while not dialog._builtin_keyboard.isVisible() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.005)

    assert dialog._builtin_keyboard.isVisible()
    dialog.reject()


def test_qt_backend_detects_an_existing_control_port_without_connecting_to_it():
    _qt_app()
    from rock5a_gui import SystemBackendThread

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        assert SystemBackendThread._port_is_bound(port) is True
    finally:
        listener.close()
    assert SystemBackendThread._port_is_bound(port) is False


def test_external_terminal_status_is_mapped_to_real_qt_health_fields():
    _qt_app()
    from rock5a_gui import SystemBackendThread

    mapped = SystemBackendThread._flatten_terminal_status({
        "cpu_percent": 23.5,
        "memory_percent": 41.0,
        "uptime_s": 900,
        "gesture": {
            "running": True,
            "control_enabled": True,
            "fps": 18.5,
            "last": {"right": {"gesture": "张开手掌"}},
        },
        "camera": {"running": True},
        "control_ws": {"running": True, "current_clients": 3},
        "audio_capture": {"running": True},
        "audio_ws": {"running": True, "last_error": ""},
    })

    assert mapped["cpu"] == 23.5
    assert mapped["mem"] == 41.0
    assert mapped["ws_clients"] == 3
    assert mapped["gesture_active"] is True
    assert mapped["camera_ready"] is True
    assert mapped["gesture_fps"] == 18.5
    assert mapped["control_enabled"] is True
    assert mapped["audio_capture_ready"] is True
    assert mapped["audio_stream_ready"] is True
    assert mapped["audio_ready"] is True
    assert mapped["status_fresh"] is True


def test_external_gesture_message_updates_control_and_last_gesture():
    _qt_app()
    from rock5a_gui import GestureFrameEmitter, SystemBackendThread

    backend = SystemBackendThread(GestureFrameEmitter())
    payload = {
        "left": {"gesture": "无"},
        "right": {"gesture": "捏合"},
        "control_enabled": True,
    }
    backend._apply_external_message(json.dumps({
        "type": "data",
        "topic": "device/rock5a/gesture",
        "payload": payload,
    }, ensure_ascii=False))

    assert backend._external_snapshot["control_ws_ready"] is True
    assert backend._external_snapshot["gesture_active"] is True
    assert backend._external_snapshot["control_enabled"] is True
    assert backend._external_snapshot["last_gesture"] == payload


def test_qt_external_mode_subscribes_to_existing_rock5a_server(monkeypatch):
    app = _qt_app()
    from rock5a_gui import GestureFrameEmitter, SystemBackendThread

    if SystemBackendThread._port_is_bound(8770):
        pytest.skip("control port 8770 is already in use")
    monkeypatch.setenv("ROCK5A_WS_TOKEN", "qt-test-token")
    server_dir = os.path.join(os.path.dirname(__file__), "..", "apps", "cloud_relay")
    sys.path.insert(0, server_dir)
    from local_ws_server import LocalWSServer

    server = LocalWSServer(host="127.0.0.1", port=8770, security_strict=False)
    emitter = GestureFrameEmitter()
    statuses = []
    emitter.status_update.connect(statuses.append)
    backend = SystemBackendThread(emitter)
    try:
        assert server.start() is True
        deadline = time.time() + 3.0
        while not server.is_running and time.time() < deadline:
            time.sleep(0.01)
        assert server.is_running is True

        backend.start()
        deadline = time.time() + 3.0
        while server.get_client_count() < 1 and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert server.get_client_count() == 1
        assert backend._system is None

        server.broadcast("device/rock5a/status", {
            "cpu_percent": 12.0,
            "memory_percent": 34.0,
            "uptime_s": 55,
            "gesture": {"running": True, "control_enabled": False, "last": None},
            "camera": {"running": True},
            "control_ws": {"running": True, "current_clients": 1},
            "audio_capture": {"running": True},
            "audio_ws": {"running": True, "last_error": ""},
        })
        deadline = time.time() + 3.0
        while not any(item.get("status_fresh") for item in statuses) and time.time() < deadline:
            app.processEvents()
            time.sleep(0.01)

        fresh = next(item for item in reversed(statuses) if item.get("status_fresh"))
        assert fresh["cpu"] == 12.0
        assert fresh["gesture_active"] is True
        assert fresh["audio_ready"] is True
        assert fresh["control_ws_ready"] is True
    finally:
        backend.request_stop()
        backend.wait(5000)
        server.stop()
