"""Serve the business dashboard build (apps/guxian_vue/dist) from the board.

The dashboard is a separate origin (default port 8090) so the terminal server on
8080 keeps refusing non-terminal builds.  Everything the page talks to stays
same-origin: /ws/* and /api/* are relayed to the terminal server, which owns
the token, Origin checks and upstream routing.  No endpoint is hard-coded in the
browser bundle; the page derives them from window.location.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
import websockets
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response

ROOT = Path(__file__).resolve().parents[2]
DIST = Path(os.environ.get("BUSINESS_DIST_DIR", ROOT / "apps" / "guxian_vue" / "dist")).resolve()
UPSTREAM = os.environ.get("BUSINESS_UPSTREAM", "http://127.0.0.1:8080").rstrip("/")
HOST = os.environ.get("BUSINESS_HOST", "0.0.0.0")
PORT = int(os.environ.get("BUSINESS_PORT", "8090"))

HOP_HEADERS = {"connection", "keep-alive", "transfer-encoding", "upgrade", "host", "content-length",
               "content-encoding"}

logger = logging.getLogger("business_server")
app = FastAPI(title="Business dashboard (board)", docs_url=None, redoc_url=None, openapi_url=None)


def _require_dist():
    if not (DIST / "index.html").is_file():
        raise RuntimeError(f"business build missing: {DIST} (cd apps/guxian_vue && npm run build)")


@app.get("/")
async def root():
    return RedirectResponse("/guxian/")


@app.get("/guxian/{path:path}", include_in_schema=False)
async def static_file(path: str):
    candidate = (DIST / path).resolve()
    try:
        candidate.relative_to(DIST)
    except ValueError:
        raise HTTPException(status_code=404)
    if path and candidate.is_file():
        return FileResponse(str(candidate))
    return FileResponse(str(DIST / "index.html"))


@app.api_route("/api/{path:path}", methods=["GET", "POST"], include_in_schema=False)
async def api_proxy(path: str, request: Request):
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_HEADERS}
    origin = request.headers.get("origin")
    if origin:
        # 8080 only serves same-origin API calls. A request that is same-origin for this
        # page (Origin host == Host) is re-labelled as the upstream origin; anything
        # else keeps its foreign Origin and is still rejected upstream.
        if urlsplit(origin).netloc == request.headers.get("host", ""):
            headers["origin"] = UPSTREAM
            headers.pop("sec-fetch-site", None)
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:  # loopback only; ignore proxy env
        try:
            upstream = await client.request(request.method, f"{UPSTREAM}/api/{path}",
                                            params=request.query_params, headers=headers,
                                            content=await request.body())
        except httpx.HTTPError as exc:
            return Response(status_code=502, content=f"upstream unavailable: {type(exc).__name__}")
    out_headers = {k: v for k, v in upstream.headers.items() if k.lower() not in HOP_HEADERS}
    return Response(content=upstream.content, status_code=upstream.status_code, headers=out_headers)


async def _relay(browser: WebSocket, route: str):
    await browser.accept()
    target = UPSTREAM.replace("http", "ws", 1) + route
    if browser.url.query:
        target += "?" + browser.url.query
    try:
        async with websockets.connect(target, origin=browser.headers.get("origin"),
                                      open_timeout=10, ping_interval=20, max_size=None) as upstream:
            async def up():
                try:
                    while True:
                        event = await browser.receive()
                        if event.get("type") == "websocket.disconnect":
                            break
                        if event.get("text") is not None:
                            await upstream.send(event["text"])
                        elif event.get("bytes") is not None:
                            await upstream.send(event["bytes"])
                except (WebSocketDisconnect, websockets.ConnectionClosed):
                    pass

            async def down():
                try:
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await browser.send_bytes(message)
                        else:
                            await browser.send_text(message)
                except (WebSocketDisconnect, websockets.ConnectionClosed):
                    pass

            tasks = {asyncio.create_task(up()), asyncio.create_task(down())}
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except Exception as exc:  # report the class only; URLs may carry tokens
        logger.warning("ws relay %s failed: %s", route, type(exc).__name__)
    finally:
        try:
            await browser.close()
        except Exception:
            pass


@app.websocket("/ws/control")
async def ws_control(websocket: WebSocket):
    await _relay(websocket, "/ws/control")


@app.websocket("/ws/audio")
async def ws_audio(websocket: WebSocket):
    await _relay(websocket, "/ws/audio")


@app.websocket("/ws/asr")
async def ws_asr(websocket: WebSocket):
    await _relay(websocket, "/ws/asr")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": (DIST / "index.html").is_file(), "dist": str(DIST)}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    _require_dist()
    uvicorn.run(app, host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
