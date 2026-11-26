"""Rock5A terminal HTTP server and same-origin WebSocket gateway."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import uvicorn
import websockets
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, field_validator
from starlette.concurrency import run_in_threadpool

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

try:
    from .config import settings
    from .runtime_status import RuntimeStatusProvider, tcp_ready
except ImportError:
    from config import settings
    from runtime_status import RuntimeStatusProvider, tcp_ready

from apps.web_manager.terminal_health import collect_terminal_health, proxy_upstream_url, probe_origin

from src.version import collect_runtime_identity
from src.wifi_manager import WiFiManager

from apps.web_manager.local_speech import (
    router as speech_router, adapter as speech_adapter,
    warm_sentence_cache, close_sentence_player,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    await warm_sentence_cache()
    try:
        yield
    finally:
        await close_sentence_player()
        await speech_adapter.close()


app = FastAPI(title="Rock5A 智能交互终端", version="2.0.0", lifespan=lifespan)
app.include_router(speech_router)

app.state.wifi_manager = WiFiManager()
app.state.runtime_status_provider = RuntimeStatusProvider()

STATIC_DIR = settings.static_dir
LEGACY_STATIC_DIR = Path(__file__).resolve().parent / "static"
VUE_PREFIX = "/guxian"
IS_VUE_DIST = (STATIC_DIR / "js").is_dir() and (STATIC_DIR / "index.html").is_file()
logger.info(
    "Rock5A terminal static directory=%s buildTarget=%s",
    STATIC_DIR,
    settings.build_target,
)
if (STATIC_DIR / "static").is_dir():
    app.mount(
        "/static", StaticFiles(directory=str(STATIC_DIR / "static")), name="static"
    )
elif LEGACY_STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(LEGACY_STATIC_DIR)), name="static")
if (STATIC_DIR / "assets").is_dir():
    app.mount(
        "/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets"
    )


@app.get("/")
async def index():
    if IS_VUE_DIST:
        return RedirectResponse(f"{VUE_PREFIX}/")
    index_path = STATIC_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=503, detail="Frontend build is unavailable")
    return FileResponse(str(index_path))


def _frontend_file(requested_path: str):
    root = STATIC_DIR.resolve()
    candidate = (root / requested_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found")
    if requested_path and candidate.is_file():
        return FileResponse(str(candidate))
    index_path = root / "index.html"
    if index_path.is_file():
        return FileResponse(str(index_path))
    raise HTTPException(status_code=503, detail="Frontend build is unavailable")


@app.get("/guxian/{requested_path:path}", include_in_schema=False)
async def guxian_frontend(requested_path: str):
    """Map the Vue publicPath prefix directly onto the production dist root."""
    return _frontend_file(requested_path)


def _with_token(url: str) -> str:
    if not settings.auth_token:
        return url
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("token", settings.auth_token)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


async def _proxy(browser_ws: WebSocket, upstream_url: str):
    driver_uri = proxy_upstream_url(_with_token(upstream_url), browser_ws.query_params)
    try:
        async with websockets.connect(
            driver_uri,
            open_timeout=settings.connect_timeout,
            ping_interval=settings.ping_interval,
            origin=browser_ws.headers.get("origin"),
        ) as driver_ws:

            async def browser_to_driver():
                try:
                    while True:
                        event = await browser_ws.receive()
                        if event.get("type") == "websocket.disconnect":
                            break
                        if event.get("text") is not None:
                            await driver_ws.send(event["text"])
                        elif event.get("bytes") is not None:
                            await driver_ws.send(event["bytes"])
                except (WebSocketDisconnect, websockets.ConnectionClosed):
                    pass

            async def driver_to_browser():
                try:
                    async for message in driver_ws:
                        if isinstance(message, bytes):
                            await browser_ws.send_bytes(message)
                        else:
                            await browser_ws.send_text(message)
                except (WebSocketDisconnect, websockets.ConnectionClosed):
                    pass

            tasks = {
                asyncio.create_task(browser_to_driver()),
                asyncio.create_task(driver_to_browser()),
            }
            _done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except (OSError, websockets.InvalidURI, websockets.WebSocketException) as exc:
        error_msg = json.dumps(
            {
                "type": "error",
                "data": {
                    "message": f"无法连接到终端服务 ({upstream_url}): {exc}"
                },
            },
            ensure_ascii=False,
        )
        try:
            await browser_ws.send_text(error_msg)
        except Exception:
            pass


async def _handle_proxy(websocket: WebSocket, upstream_url: str):
    await websocket.accept()
    try:
        await _proxy(websocket, upstream_url)
    except Exception as exc:
        logger.error("WebSocket proxy failed: %s", type(exc).__name__)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass


@app.websocket("/ws")
async def websocket_proxy(websocket: WebSocket):
    """Backward-compatible alias for the control channel."""
    await _handle_proxy(websocket, settings.control_ws_url)


@app.websocket("/ws/control")
async def control_websocket_proxy(websocket: WebSocket):
    await _handle_proxy(websocket, settings.control_ws_url)


def _streaming_url():
    url = os.environ.get("O6N_STREAMING_ASR_WS_URL", "ws://127.0.0.1:8769")
    if urlsplit(url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("streaming_asr_requires_loopback")
    return url


@app.websocket("/ws/asr")
async def streaming_asr_proxy(websocket: WebSocket):
    if os.environ.get("O6N_STREAMING_ASR") != "1":
        await websocket.close(code=1008, reason="streaming_asr_disabled")
        return
    await _handle_proxy(websocket, _streaming_url())


@app.get("/api/streaming-asr/health")
async def streaming_asr_health():
    enabled = os.environ.get("O6N_STREAMING_ASR") == "1"
    result = {"enabled": enabled, "ready": False, "mock": False, "hardware_verified": False}
    if enabled:
        try:
            async with websockets.connect(_with_token(_streaming_url()), origin=probe_origin(),
                    open_timeout=2, close_timeout=1) as ws:
                await ws.send(json.dumps({"type":"speech.control","payload":{"command":"start",
                    "sample_rate":16000,"channels":1,"sample_format":"s16le"}}))
                welcome = json.loads(await asyncio.wait_for(ws.recv(), 2))
                payload = welcome.get("payload", {})
                result.update(ready=payload.get("event") == "ready" and payload.get("mock") is False,
                              backend=payload.get("backend"), error=payload.get("errorCode"))
        except Exception as exc:
            result["error"] = type(exc).__name__
    return result


@app.websocket("/ws/audio")
async def audio_websocket_proxy(websocket: WebSocket):
    await _handle_proxy(websocket, settings.audio_ws_url)


def _tcp_ready(url: str) -> bool:
    """Compatibility wrapper retained for older callers."""
    return tcp_ready(url)


@app.get("/api/health")
@app.get("/api/terminal/health")
async def health():
    result = await collect_terminal_health(
        _with_token(settings.control_ws_url), _with_token(settings.audio_ws_url),
        websockets.connect, timeout=min(settings.connect_timeout, 2.0), origin=probe_origin(),
    )
    result["features"] = {
        "virtual_keyboard": settings.virtual_keyboard_enabled,
        "wifi_management": settings.wifi_management_enabled,
    }
    return result



def _wifi_manager():
    return app.state.wifi_manager


class NetworkConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ssid: StrictStr
    password: Optional[StrictStr] = None
    prefer_saved: StrictBool = True

    @field_validator("ssid")
    @classmethod
    def validate_ssid(cls, value):
        if value != value.strip():
            raise ValueError("SSID must not have leading or trailing whitespace")
        if not value or len(value.encode("utf-8")) > 32:
            raise ValueError("SSID must contain 1 to 32 UTF-8 bytes")
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("SSID contains control characters")
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        if value is None:
            return value
        if len(value.encode("utf-8")) > 256:
            raise ValueError("password is too long")
        if "\x00" in value or "\r" in value or "\n" in value:
            raise ValueError("password contains forbidden control characters")
        return value


class NetworkDisconnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device: StrictStr = ""

    @field_validator("device")
    @classmethod
    def validate_device(cls, value):
        if value and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", value):
            raise ValueError("invalid network device")
        return value


@app.get("/api/system/version")
async def system_version():
    identity = await run_in_threadpool(collect_runtime_identity)
    return identity.to_dict()


@app.get("/api/system/status")
async def system_status():
    provider = app.state.runtime_status_provider
    return await run_in_threadpool(provider.collect, settings, _wifi_manager())


def _require_wifi_enabled() -> None:
    if not settings.wifi_management_enabled:
        raise HTTPException(status_code=503, detail="Wi-Fi management is disabled")


@app.get("/api/network/status")
async def network_status():
    _require_wifi_enabled()
    result = await run_in_threadpool(_wifi_manager().get_status)
    return asdict(result)


@app.get("/api/network/scan")
async def network_scan():
    _require_wifi_enabled()
    result = await run_in_threadpool(_wifi_manager().scan_networks)
    return asdict(result)


@app.post("/api/network/connect")
async def network_connect(request: NetworkConnectRequest):
    _require_wifi_enabled()
    scan = await run_in_threadpool(_wifi_manager().scan_networks, False)
    if not scan.success:
        raise HTTPException(status_code=503, detail=scan.message)
    network = next((item for item in scan.networks if item.ssid == request.ssid), None)
    if network is None:
        raise HTTPException(status_code=404, detail="Wi-Fi network is not visible")
    result = await run_in_threadpool(
        _wifi_manager().connect,
        network,
        request.password,
        request.prefer_saved,
    )
    return asdict(result)


@app.post("/api/network/disconnect")
async def network_disconnect(request: NetworkDisconnectRequest):
    _require_wifi_enabled()
    result = await run_in_threadpool(_wifi_manager().disconnect, request.device)
    return asdict(result)


# Gesture debug picture: relay the runtime's on-demand MJPEG stream (src/gesture_debug_stream.py).
# Plain asyncio sockets (loopback only) so no extra HTTP client dependency is needed.
GESTURE_STREAM_HOST, GESTURE_STREAM_PORT = "127.0.0.1", 8781


async def _gesture_upstream(path: str):
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(GESTURE_STREAM_HOST, GESTURE_STREAM_PORT), timeout=2)
    writer.write(f"GET {path} HTTP/1.0\r\nHost: {GESTURE_STREAM_HOST}\r\n\r\n".encode())
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3)
    if b" 200 " not in head.split(b"\r\n", 1)[0]:
        writer.close()
        raise ConnectionError("gesture stream unavailable")
    return reader, writer


@app.get("/api/gesture/stream")
async def gesture_stream():
    from fastapi.responses import StreamingResponse
    try:
        reader, writer = await _gesture_upstream("/gesture/stream")
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        raise HTTPException(503, "gesture_stream_unavailable")

    async def relay():
        try:
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            writer.close()

    return StreamingResponse(relay(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@app.get("/api/gesture/state")
async def gesture_state():
    from fastapi.responses import Response
    try:
        reader, writer = await _gesture_upstream("/gesture/state")
        body = await asyncio.wait_for(reader.read(), timeout=2)
        writer.close()
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        body = json.dumps({"available": False}).encode()
    return Response(content=body, media_type="application/json", headers={"Cache-Control": "no-store"})


@app.get("/{requested_path:path}", include_in_schema=False)
async def spa_fallback(requested_path: str):
    """Serve production Vue files and return index.html for client-side routes."""
    return _frontend_file(requested_path)


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
        log_level="info",
    )


if __name__ == "__main__":
    main()
