import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_formal_app_uses_one_context_and_coordinator_for_three_services():
    app = text("apps/guxian_vue/src/App.vue")
    coordinator = text("apps/guxian_vue/src/services/rock5aConnectionCoordinator.js")
    assert "getRock5aConnectionContextStore()" in app
    assert "connectAssistant: connectAssistantClient" in app
    assert "this.gesture.connect(context" in coordinator
    assert "this.voice.connect(context" in coordinator
    assert "this.connectAssistant(context" in coordinator


def test_device_switch_disconnects_all_services_before_reconnect():
    source = text("apps/guxian_vue/src/services/rock5aConnectionCoordinator.js")
    disconnect = source.index("async _disconnectCurrent()")
    assert source.index("this.disconnectAssistant()", disconnect) < source.index("this.voice.disconnect()", disconnect)
    assert source.index("this.voice.disconnect()", disconnect) < source.index("this.gesture.disconnect()", disconnect)


def test_production_assistant_requires_context_and_has_no_localhost_default():
    source = text("apps/guxian_vue/src/services/assistantClient.js")
    example = text("apps/guxian_vue/.env.example")
    assert "PRODUCTION_CONTEXT_REQUIRED" in source
    assert "production && !manualOverrideEnabled" in source
    assert "VUE_APP_ASSISTANT_WS_URL=\n" in example
    assert "VUE_APP_ASSISTANT_WS_URL=ws://127.0.0.1" not in example


def test_discovery_failure_enters_manual_fallback_without_infinite_timer():
    app = text("apps/guxian_vue/src/App.vue")
    assert "'manual-required'" in app
    assert "connectManualRock5a" in app
    assert "setTimeout(() =>" not in app[app.index("async retryDiscovery()"):app.index("_selectDevice(devices)")]


def test_manual_connection_validates_ip_ports_and_both_channels():
    source = text("apps/guxian_vue/src/services/rock5aConnectionContext.js")
    assert "isValidManualIp" in source
    assert "INVALID_IP" in source
    assert "INVALID_PORT" in source
    assert "Promise.all" in source
    assert "context.controlWsUrl" in source
    assert "context.audioWsUrl" in source


def test_https_ws_mixed_content_is_explicitly_blocked():
    source = text("apps/guxian_vue/src/services/rock5aConnectionContext.js")
    assert "HTTPS_WS_MIXED_CONTENT" in source
    assert "browserBlocked = true" in source
    assert "replace('ws://', 'wss://')" not in source


def test_tokens_are_redacted_and_recent_device_excludes_token():
    source = text("apps/guxian_vue/src/services/rock5aConnectionContext.js")
    diagnostics = text("apps/guxian_vue/src/components/ConnectionDiagnostics.vue")
    assert "[REDACTED]" in source
    recent_block = source[source.index("this._storage.setItem"):source.index("_emit()", source.index("this._storage.setItem"))]
    assert "token:" not in recent_block
    assert "d.token," not in diagnostics
    assert "tokenState" in diagnostics


@pytest.mark.skipif(not (ROOT / "apps/guxian_vue/discovery_helper.py").exists(),
                    reason="需要原项目的局域网发现助手 apps/guxian_vue/discovery_helper.py，不在本仓库中")
def test_discovery_helper_is_local_single_instance_and_has_no_scan_or_shell_api():
    source = text("apps/guxian_vue/discovery_helper.py")
    assert 'DEFAULT_HOST = "127.0.0.1"' in source
    assert "SingleInstanceLock" in source
    assert "--health-check" in source
    assert "_scan_subnet" not in source
    assert 'self.path == "/discover"' in source
    assert 'self.path == "/health"' in source
    assert "do_POST" not in source
    assert "shell=True" not in source


def test_terminal_missing_never_falls_back_to_business_dist(monkeypatch, tmp_path):
    from apps.web_manager import config

    fake_root = tmp_path / "repo"
    business = fake_root / "apps" / "guxian_vue" / "dist"
    business.mkdir(parents=True)
    (business / "index.html").write_text("business", encoding="utf-8")
    monkeypatch.setattr(config, "REPOSITORY_ROOT", fake_root)
    monkeypatch.delenv("WEB_STATIC_DIR", raising=False)
    monkeypatch.delenv("WEB_DEBUG", raising=False)
    monkeypatch.delenv("WEB_ALLOW_BUSINESS_DIST_FALLBACK", raising=False)
    with pytest.raises(RuntimeError, match="npm run build:terminal"):
        config._static_dir()


@pytest.mark.skipif(not (ROOT / "scripts/deploy_business_dist.ps1").exists(),
                    reason="需要原项目的业务大屏部署脚本 scripts/deploy_business_dist.*，不在本仓库中")
def test_build_targets_and_deployment_destinations_are_isolated():
    business = text("apps/guxian_vue/scripts/build-business.js")
    terminal = text("apps/guxian_vue/scripts/build-terminal.js")
    deploy = text("scripts/deploy_business_dist.ps1") + text("scripts/deploy_business_dist.sh")
    assert "business-dashboard" in business
    assert "rock5a-local-terminal" in terminal
    assert "Refusing to deploy non-business buildTarget" in deploy
    assert "SERVER_DIST_PATH" in deploy
    assert "8.148.28.179" not in deploy


def test_build_info_has_reproducibility_fields():
    source = text("apps/guxian_vue/scripts/generate-build-info.js")
    for field in ("commit", "dirty", "buildTime", "buildTarget", "runtimeMode"):
        assert field in source


def test_business_predeploy_forbids_simulation_8780_and_provider_keys():
    verifier = text("apps/guxian_vue/scripts/verify-business-dist.js")
    builder = text("apps/guxian_vue/scripts/build-business.js")
    assert "simulateGesturePointer|simulateSpeech" in verifier
    assert ":8780" in verifier
    assert "provider credential" in verifier
    assert "VUE_APP_ASSISTANT_WS_URL: ''" in builder


def test_formal_diagnostic_panel_is_read_only_for_secrets():
    app = text("apps/guxian_vue/src/App.vue")
    panel = text("apps/guxian_vue/src/components/ConnectionDiagnostics.vue")
    for marker in ("pageProtocol", "helperHealth", "clientRole", "sessionId", "runtimeEnabled", "demoFloodMode"):
        assert marker in app
    assert "设备会话 Token" in panel
    assert "configured" in app
    assert "API Key" not in panel


@pytest.mark.skipif(not (ROOT / "reports/competition_connection_closure.json").exists(),
                    reason="需要原项目的闭环测试报告 reports/competition_connection_closure.json，不在本仓库中")
def test_closure_report_has_only_allowed_terminal_status():
    report = json.loads(text("reports/competition_connection_closure.json"))
    assert report["status"] in {
        "READY_FOR_REAL_DEVICE_TEST",
        "BLOCKED_BY_HTTPS_WSS",
        "BLOCKED_BY_SERVER_CONFIG",
        "BLOCKED_BY_DEVICE_CONFIG",
    }
