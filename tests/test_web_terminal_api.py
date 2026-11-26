import logging
from pathlib import Path
import sys

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.wifi_manager import (  # noqa: E402
    WiFiNetwork,
    WiFiOperationResult,
    WiFiScanResult,
    WiFiStatus,
)
from apps.web_manager import server as web_server  # noqa: E402


app = web_server.app


class FakeWiFiManager:
    def __init__(self):
        self.network = WiFiNetwork(
            ssid="Office",
            signal=82,
            security="WPA2",
            saved_name="Office",
            saved_uuid="saved-office",
        )
        self.connect_calls = []
        self.disconnect_calls = []

    def get_status(self):
        return WiFiStatus(
            available=True,
            connected=True,
            device="wlan0",
            state="connected",
            ssid="Office",
            signal=82,
            ip_addresses=("192.0.2.24/24",),
            message="connected",
        )

    def scan_networks(self, rescan=True):
        return WiFiScanResult(
            success=True,
            available=True,
            networks=(self.network,),
            message="one network",
        )

    def connect(self, network, password=None, prefer_saved=True):
        self.connect_calls.append((network, password, prefer_saved))
        return WiFiOperationResult(True, "connected")

    def disconnect(self, device=""):
        self.disconnect_calls.append(device)
        return WiFiOperationResult(True, "disconnected")


class FakeStatusProvider:
    def collect(self, _settings, wifi_manager):
        assert isinstance(wifi_manager, FakeWiFiManager)
        return {
            "cpu": {"available": True, "value": 12.5, "unit": "percent"},
            "temperature": {
                "available": False,
                "value": None,
                "reason": "temperature_sensor_unavailable",
            },
            "camera": {
                "available": False,
                "value": None,
                "reason": "runtime_status_not_connected",
            },
        }


def client_with_fakes():
    wifi = FakeWiFiManager()
    app.state.wifi_manager = wifi
    app.state.runtime_status_provider = FakeStatusProvider()
    return TestClient(app), wifi


def test_system_version_uses_repository_identity():
    client, _wifi = client_with_fakes()

    response = client.get("/api/system/version")

    assert response.status_code == 200
    payload = response.json()
    assert payload["app_version"] == (ROOT / "VERSION").read_text(
        encoding="utf-8"
    ).strip()
    assert payload["repository_path"] == str(ROOT.resolve())
    assert payload["websocket_port"] == 8770


def test_system_status_preserves_explicit_unavailable_metrics():
    client, _wifi = client_with_fakes()

    response = client.get("/api/system/status")

    assert response.status_code == 200
    assert response.json()["cpu"]["value"] == 12.5
    assert response.json()["temperature"] == {
        "available": False,
        "value": None,
        "reason": "temperature_sensor_unavailable",
    }
    assert response.json()["camera"]["available"] is False


def test_network_status_and_scan_serialize_existing_wifi_contract():
    client, _wifi = client_with_fakes()

    status = client.get("/api/network/status")
    scan = client.get("/api/network/scan")

    assert status.status_code == 200
    assert status.json()["ssid"] == "Office"
    assert status.json()["ip_addresses"] == ["192.0.2.24/24"]
    assert scan.status_code == 200
    assert scan.json()["networks"][0]["security"] == "WPA2"
    assert scan.json()["networks"][0]["signal"] == 82


def test_connect_uses_server_scan_result_and_never_returns_or_logs_password(caplog):
    client, wifi = client_with_fakes()
    secret = "private a b;$secret"

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/network/connect",
            json={"ssid": "Office", "password": secret, "prefer_saved": False},
        )

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "message": "connected",
        "requires_password": False,
        "used_saved_connection": False,
    }
    assert wifi.connect_calls == [(wifi.network, secret, False)]
    assert secret not in response.text
    assert secret not in caplog.text


def test_connect_rejects_unknown_or_malformed_ssid_without_connecting():
    client, wifi = client_with_fakes()

    unknown = client.post("/api/network/connect", json={"ssid": "Unknown"})
    control_character = client.post(
        "/api/network/connect", json={"ssid": "Bad\nSSID", "password": "secret"}
    )
    oversized = client.post("/api/network/connect", json={"ssid": "水" * 11})
    coerced = client.post("/api/network/connect", json={"ssid": 123})
    extra = client.post(
        "/api/network/connect", json={"ssid": "Office", "command": "arbitrary"}
    )

    assert unknown.status_code == 404
    assert control_character.status_code == 422
    assert oversized.status_code == 422
    assert coerced.status_code == 422
    assert extra.status_code == 422
    assert wifi.connect_calls == []


def test_disconnect_validates_device_before_calling_manager():
    client, wifi = client_with_fakes()

    invalid = client.post(
        "/api/network/disconnect", json={"device": "wlan0;shutdown"}
    )
    valid = client.post("/api/network/disconnect", json={"device": "wlan0"})

    assert invalid.status_code == 422
    assert valid.status_code == 200
    assert wifi.disconnect_calls == ["wlan0"]


def test_spa_history_route_returns_frontend_index():
    client, _wifi = client_with_fakes()

    response = client.get("/terminal/settings")

    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_guxian_public_path_strips_prefix_when_serving_dist_asset(
    tmp_path, monkeypatch
):
    dist = tmp_path / "dist"
    js_dir = dist / "js"
    js_dir.mkdir(parents=True)
    (dist / "index.html").write_text("<html>fixture index</html>", encoding="utf-8")
    fixture = js_dir / "fixture.js"
    fixture.write_bytes(b"window.fixtureLoaded = true;\n")
    monkeypatch.setattr(web_server, "STATIC_DIR", dist)
    monkeypatch.setattr(web_server, "IS_VUE_DIST", True)
    client, _wifi = client_with_fakes()

    response = client.get(f"/guxian/js/{fixture.name}")

    assert response.status_code == 200
    assert response.content == fixture.read_bytes()
    assert "text/html" not in response.headers["content-type"]


def test_root_redirects_to_vue_public_path(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "js").mkdir(parents=True)
    (dist / "index.html").write_text("<html>fixture index</html>", encoding="utf-8")
    monkeypatch.setattr(web_server, "STATIC_DIR", dist)
    monkeypatch.setattr(web_server, "IS_VUE_DIST", True)
    client, _wifi = client_with_fakes()

    response = client.get("/", follow_redirects=False)

    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/guxian/"
