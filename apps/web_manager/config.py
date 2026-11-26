"""Web Manager configuration.

The manager runs on Rock5A and proxies the local terminal services.  Environment
variables keep deployment-specific addresses out of source code while the
``settings`` object preserves the API expected by ``server.py``.
"""

import os
import json
from dataclasses import dataclass
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _static_dir() -> Path:
    configured = os.environ.get("WEB_STATIC_DIR", "").strip()
    if configured:
        selected = Path(configured).expanduser().resolve()
        if not (selected / "index.html").is_file():
            raise RuntimeError(
                f"WEB_STATIC_DIR has no index.html: {selected}. "
                "Build with: cd apps/guxian_vue && npm run build:terminal"
            )
        return selected
    terminal_dist = REPOSITORY_ROOT / "apps" / "guxian_vue" / "dist-terminal"
    if (terminal_dist / "index.html").is_file():
        return terminal_dist
    if _env_bool("WEB_DEBUG", False) and _env_bool(
        "WEB_ALLOW_BUSINESS_DIST_FALLBACK", False
    ):
        business_dist = REPOSITORY_ROOT / "apps" / "guxian_vue" / "dist"
        if (business_dist / "index.html").is_file():
            return business_dist
    raise RuntimeError(
        f"Rock5A terminal build is missing: {terminal_dist}. "
        "Run: cd apps/guxian_vue && npm run build:terminal. "
        "Production never falls back to the business dist."
    )


def _build_target(static_dir: Path) -> str:
    build_info = static_dir / "build-info.json"
    try:
        payload = json.loads(build_info.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Invalid or missing terminal build-info.json: {build_info}") from exc
    target = str(payload.get("buildTarget") or "")
    development_fallback = _env_bool("WEB_DEBUG", False) and _env_bool(
        "WEB_ALLOW_BUSINESS_DIST_FALLBACK", False
    )
    if target != "rock5a-local-terminal" and not development_fallback:
        raise RuntimeError(
            f"Kiosk refuses buildTarget={target or 'missing'}; expected rock5a-local-terminal"
        )
    return target


SELECTED_STATIC_DIR = _static_dir()
SELECTED_BUILD_TARGET = _build_target(SELECTED_STATIC_DIR)


@dataclass(frozen=True)
class Settings:
    host: str = os.environ.get("WEB_HOST", "0.0.0.0")
    port: int = int(
        os.environ.get("WEB_PORT", os.environ.get("WEB_TERMINAL_PORT", "8080"))
    )
    debug: bool = _env_bool("WEB_DEBUG", False)
    control_ws_url: str = os.environ.get(
        "ROCK5A_CONTROL_WS_URL", "ws://127.0.0.1:8770"
    )
    audio_ws_url: str = os.environ.get(
        "ROCK5A_AUDIO_WS_URL", "ws://127.0.0.1:8771"
    )
    connect_timeout: float = float(os.environ.get("WS_CONNECT_TIMEOUT", "10"))
    ping_interval: float = float(os.environ.get("WS_PING_INTERVAL", "20"))
    auth_token: str = os.environ.get("ROCK5A_WS_TOKEN", "").strip()
    static_dir: Path = SELECTED_STATIC_DIR
    build_target: str = SELECTED_BUILD_TARGET
    wifi_management_enabled: bool = _env_bool("WIFI_MANAGEMENT_ENABLED", True)
    virtual_keyboard_enabled: bool = _env_bool("VIRTUAL_KEYBOARD_ENABLED", True)


settings = Settings()

# Backward-compatible constants for older scripts.
WEB_HOST = settings.host
WEB_PORT = settings.port
PC_DRIVER_WS_URL = settings.control_ws_url
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")
STATIC_DIR = str(settings.static_dir)
WS_CONNECT_TIMEOUT = int(settings.connect_timeout)
WS_PING_INTERVAL = int(settings.ping_interval)
