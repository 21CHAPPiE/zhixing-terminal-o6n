"""Single-source application and build identity helpers.

The application version lives only in the repository-root ``VERSION`` file.
Runtime callers and the frontend build both read that same file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = REPOSITORY_ROOT / "VERSION"
DEFAULT_CONFIG_FILE = REPOSITORY_ROOT / "config.yaml"
DEFAULT_WS_PORT = 8770


def _read_text(path: Path, default: str = "unknown") -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
        return value or default
    except OSError:
        return default


APP_VERSION = _read_text(VERSION_FILE)


def _git(*args: str, root: Path = REPOSITORY_ROOT) -> str:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return completed.stdout.strip() if completed.returncode == 0 else "unknown"


def git_commit(root: Path = REPOSITORY_ROOT) -> str:
    return _git("rev-parse", "HEAD", root=root)


def git_branch(root: Path = REPOSITORY_ROOT) -> str:
    return _git("branch", "--show-current", root=root)


def frontend_build_info(root: Path = REPOSITORY_ROOT) -> dict:
    configured = os.getenv("WEB_STATIC_DIR", "").strip()
    candidates = [
        Path(configured) / "build-info.json" if configured else None,
        root / "apps" / "guxian_vue" / "dist-terminal" / "build-info.json",
        root / "apps" / "guxian_vue" / "dist" / "build-info.json",
    ]
    for path in candidates:
        if path is None:
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(value, dict):
                return value
        except (OSError, ValueError, TypeError):
            continue
    return {}


def _truthy(value: Optional[str]) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def mock_enabled() -> bool:
    explicit = (
        "MOCK_ENABLED",
        "USE_MOCK",
        "ROCK5A_USE_MOCK",
        "GESTURE_USE_MOCK",
        "AUDIO_USE_MOCK",
    )
    return any(_truthy(os.getenv(name)) for name in explicit)


@dataclass(frozen=True)
class RuntimeIdentity:
    app_version: str
    git_commit: str
    git_branch: str
    repository_path: str
    python_executable: str
    python_virtual_environment: str
    config_path: str
    competition_runtime_enabled: bool
    websocket_port: int
    runtime_container_enabled: bool
    mock_enabled: bool
    frontend_version: str
    frontend_commit: str
    run_mode: str

    def to_dict(self) -> dict:
        return asdict(self)


def collect_runtime_identity(
    *,
    runtime_container_enabled: Optional[bool] = None,
    run_mode: Optional[str] = None,
    root: Path = REPOSITORY_ROOT,
) -> RuntimeIdentity:
    competition = _truthy(os.getenv("COMPETITION_RUNTIME_ENABLED", "true"))
    port = int(os.getenv("ROCK5A_WS_PORT", str(DEFAULT_WS_PORT)))
    build = frontend_build_info(root)
    config = Path(os.getenv("APP_CONFIG_PATH", str(root / "config.yaml"))).resolve()
    venv = os.getenv("VIRTUAL_ENV") or str(Path(sys.prefix).resolve())
    return RuntimeIdentity(
        app_version=APP_VERSION,
        git_commit=git_commit(root),
        git_branch=git_branch(root),
        repository_path=str(root.resolve()),
        python_executable=str(Path(sys.executable).resolve()),
        python_virtual_environment=venv,
        config_path=str(config),
        competition_runtime_enabled=competition,
        websocket_port=port,
        runtime_container_enabled=(
            competition if runtime_container_enabled is None else runtime_container_enabled
        ),
        mock_enabled=mock_enabled(),
        frontend_version=str(build.get("version", "missing")),
        frontend_commit=str(build.get("commit", "missing")),
        run_mode=run_mode or ("competition" if competition else "legacy"),
    )


def print_runtime_identity(identity: RuntimeIdentity, *, prefix: str = "[VERSION]") -> None:
    fields = (
        ("APP_VERSION", identity.app_version),
        ("Git commit", identity.git_commit),
        ("Git branch", identity.git_branch),
        ("Repository", identity.repository_path),
        ("Python", identity.python_executable),
        ("Virtual environment", identity.python_virtual_environment),
        ("Config", identity.config_path),
        ("COMPETITION_RUNTIME_ENABLED", str(identity.competition_runtime_enabled).lower()),
        ("WebSocket port", identity.websocket_port),
        ("RuntimeContainer", "enabled" if identity.runtime_container_enabled else "disabled"),
        ("Mock", "enabled" if identity.mock_enabled else "disabled"),
        ("Frontend version", identity.frontend_version),
        ("Frontend commit", identity.frontend_commit),
        ("Run mode", identity.run_mode),
    )
    for label, value in fields:
        print(f"{prefix} {label}: {value}", flush=True)


__all__ = [
    "APP_VERSION",
    "DEFAULT_CONFIG_FILE",
    "DEFAULT_WS_PORT",
    "REPOSITORY_ROOT",
    "RuntimeIdentity",
    "collect_runtime_identity",
    "frontend_build_info",
    "git_branch",
    "git_commit",
    "mock_enabled",
    "print_runtime_identity",
]
