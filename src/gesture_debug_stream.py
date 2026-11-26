"""手势调试 MJPEG 流：把带标注的手势帧通过一个轻量 HTTP 服务对外提供。

设计约束（与手势关键路径解耦）：
- 只有当有 HTTP 客户端正在观看时才编码 JPEG（无人看 = 零开销）。
- 编码在独立线程里做，绝不阻塞手势主循环；主循环只是把最新帧塞进一个
  单槽缓冲（覆盖式），编码线程按自己的节奏取。
- 输出限流到 ~12fps，避免和 30fps 的识别抢 CPU。
- 附带最近一次的分类文字状态（左右手手势 / 双手联动 / 置信度 / control_state），
  编码进一个 JSON 边车端点，供前端文字面板读取。

对外端点（默认 127.0.0.1:8781）：
  GET /gesture/stream  -> multipart/x-mixed-replace MJPEG
  GET /gesture/state   -> application/json 最近一次分类状态
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2


class GestureDebugStream:
    STREAM_FPS = 12.0
    JPEG_QUALITY = 70

    def __init__(self, host: str = "127.0.0.1", port: int = 8781):
        self._host = host
        self._port = port
        self._lock = threading.Lock()
        self._frame = None          # 最新一帧 (BGR np.ndarray)，覆盖式
        self._frame_id = 0
        self._state = {}            # 最近一次分类文字状态
        self._viewers = 0           # 当前观看者数量
        self._server = None
        self._thread = None
        self._started = False

    # ── 供手势流水线调用的帧回调（每帧调用，极轻量）─────────────
    def on_frame(self, frame, gesture_str="", confidence=0.0, **state):
        # 无人观看时直接丢弃，零编码开销。
        if self._viewers <= 0 or frame is None:
            return
        with self._lock:
            self._frame = frame
            self._frame_id += 1
            self._state = {
                "gesture": gesture_str,
                "confidence": round(float(confidence), 3),
                "left_gesture": state.get("left_gesture", "无"),
                "right_gesture": state.get("right_gesture", "无"),
                "combined_gesture": state.get("combined_gesture", "none"),
                "control_enabled": bool(state.get("control_enabled", False)),
                "timestamp": time.time(),
            }

    def _snapshot(self):
        with self._lock:
            return self._frame, self._frame_id, dict(self._state)

    def _viewer_enter(self):
        with self._lock:
            self._viewers += 1

    def _viewer_exit(self):
        with self._lock:
            self._viewers = max(0, self._viewers - 1)

    def start(self):
        if self._started:
            return
        self._started = True
        handler = _make_handler(self)
        self._server = ThreadingHTTPServer((self._host, self._port), handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="gesture_debug_stream", daemon=True
        )
        self._thread.start()

    def stop(self):
        if self._server:
            try:
                self._server.shutdown()
            except Exception:
                pass


def _make_handler(stream: "GestureDebugStream"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # 静默，避免刷日志

        def do_GET(self):
            if self.path.rstrip("/") == "/gesture/state":
                self._serve_state()
            elif self.path.rstrip("/") == "/gesture/stream":
                self._serve_stream()
            else:
                self.send_error(404)

        def _serve_state(self):
            _, _, state = stream._snapshot()
            body = json.dumps(state).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _serve_stream(self):
            stream._viewer_enter()
            self.send_response(200)
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=frame"
            )
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            interval = 1.0 / stream.STREAM_FPS
            last_id = -1
            encode_params = [cv2.IMWRITE_JPEG_QUALITY, stream.JPEG_QUALITY]
            try:
                while True:
                    frame, fid, _ = stream._snapshot()
                    if frame is not None and fid != last_id:
                        last_id = fid
                        ok, buf = cv2.imencode(".jpg", frame, encode_params)
                        if ok:
                            chunk = buf.tobytes()
                            self.wfile.write(b"--frame\r\n")
                            self.wfile.write(b"Content-Type: image/jpeg\r\n")
                            self.wfile.write(
                                f"Content-Length: {len(chunk)}\r\n\r\n".encode()
                            )
                            self.wfile.write(chunk)
                            self.wfile.write(b"\r\n")
                    time.sleep(interval)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                stream._viewer_exit()

    return Handler
