#!/usr/bin/env python3
"""
audio_ws_stream.py — Rock5a reSpeaker 麦克风音频 WebSocket 流式传输
将 reSpeaker XVF3800 采集的音频（16kHz, int16, mono）实时推送到浏览器，
替代浏览器自带的 getUserMedia 麦克风。

端口：8771
数据格式：二进制 WebSocket 帧，每帧 640 samples (1280 bytes) int16 PCM

NEW: 支持接收浏览器发送的 TTS 音频，通过 ReSpeaker 播放
"""

import asyncio
import hmac
import json
import logging
import math
import os
import socket
import ssl
import threading
import time
from pathlib import Path
from queue import Queue, Empty
from typing import Set, Optional, Dict
from urllib.parse import parse_qs, urlparse

import numpy as np

try:
    from scipy.signal import resample_poly
    _SCIPY_OK = True
except ImportError:
    _SCIPY_OK = False

try:
    import sounddevice as sd
    _SD_OK = True
except ImportError:
    _SD_OK = False
    sd = None

logger = logging.getLogger(__name__)

try:
    import websockets
    from websockets.server import WebSocketServerProtocol
    WS_AVAILABLE = True
except ImportError:
    WS_AVAILABLE = False
    WebSocketServerProtocol = None
    logger.warning("websockets 未安装，音频 WS 流不可用")


def _build_ssl_context() -> Optional[ssl.SSLContext]:
    """从 ROCK5A_TLS_CERT/ROCK5A_TLS_KEY 环境变量加载自签名证书。

    与 server/local_ws_server.py 保持一致：HTTPS 页面连 ws:// 会被浏览器
    mixed-content 拦截，必须升级为 wss://；未配置证书时回退明文 ws。
    """
    cert_path = os.getenv("ROCK5A_TLS_CERT", "").strip()
    key_path = os.getenv("ROCK5A_TLS_KEY", "").strip()
    if not cert_path or not key_path:
        return None
    if not Path(cert_path).is_file() or not Path(key_path).is_file():
        logger.warning(
            "ROCK5A_TLS_CERT/ROCK5A_TLS_KEY 已设置但文件不存在，回退明文 ws: %s / %s",
            cert_path, key_path)
        return None
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


# ────────────────────────────────────────────────────────────────────────────
# 抗混叠降采样 (48kHz → 16kHz)
# 替代原来 chunk[::3] 的简单抽取 — 那会把 >8kHz 的高频混叠回基带，
# 严重影响讯飞 STT 识别率。
# ────────────────────────────────────────────────────────────────────────────

_INT16_MAX = 32767
_INT16_MIN = -32768


def resample_to_int16(sig: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """
    将音频重采样到 ``sr_out`` 并以 int16 PCM 返回。

    - 同采样率：原样返回（仅做 int16 安全转换）。
    - 不同采样率：使用 scipy.signal.resample_poly 做抗混叠 polyphase
      降/升采样；sciPy 不可用时回退到线性抽取并打印警告。
    - float 输入按惯例视为 [-1, 1]，缩放为 int16 满量程。
    - int 输入视为真实 PCM 样本，不缩放。

    Args:
        sig: int16 或 float 浮点音频样本。
        sr_in: 输入采样率。
        sr_out: 目标采样率。

    Returns:
        np.ndarray (dtype=int16, C-contiguous)
    """
    if sig.size == 0:
        return np.zeros(0, dtype=np.int16)

    sr_in = int(sr_in)
    sr_out = int(sr_out)

    # ── 同采样率：直通 ──
    if sr_in == sr_out:
        if sig.dtype == np.int16:
            return np.ascontiguousarray(sig, dtype=np.int16)
        # float in [-1, 1] -> int16
        return np.clip(sig * _INT16_MAX, _INT16_MIN, _INT16_MAX).astype(np.int16)

    # ── 不同采样率：先转 float64 ──
    if sig.dtype == np.int16:
        x = sig.astype(np.float64)            # 真实 PCM 样本
    else:
        # 视为 float ∈ [-1, 1]
        x = sig.astype(np.float64) * _INT16_MAX

    g = math.gcd(sr_in, sr_out)
    up = sr_out // g
    down = sr_in // g

    if _SCIPY_OK:
        # resample_poly 内部构造了 polyphase 抗混叠 FIR lowpass
        y = resample_poly(x, up, down, padtype='line')
    else:
        # 回退：有损抽取 (仅在 scipy 缺失时)
        ratio = sr_in / sr_out
        step = max(1, int(round(ratio)))
        y = x[::step]

    # 四舍五入并裁剪到 int16 范围，避免满量程越界 (32768)
    return np.clip(np.round(y), _INT16_MIN, _INT16_MAX).astype(np.int16)


class AudioWSStream:
    """
    Rock5a 音频 WebSocket 流服务

    从 AudioCapture 获取原始音频数据（16kHz int16 PCM），
    通过 WebSocket 广播给所有连接的浏览器客户端。
    浏览器收到后可直接送入讯飞 STT WebSocket，无需重采样。

    同时支持接收浏览器发来的 TTS 音频，通过 AudioPlayer 的 OutputStream 播放
    （避免在同一设备上同时打开两个 sd 输出流导致静音）。
    """

    SAMPLES_PER_FRAME = 640      # 40ms at 16kHz，降低语音交互首包延迟
    WS_PORT = 8771
    # TTS 分块大小：与 AudioPlayer UDP 路径一致（~640ms @16kHz）
    TTS_CHUNK_SAMPLES = 10240
    # resample_poly 输入侧攒批时长。AudioCapture 每次回调只产出 512 samples
    # (~10.7ms @48kHz)，之前每个 512-sample 小块各自独立调用一次
    # resample_poly——它是无状态的 FIR 滤波器，每次调用都要在块边界重新
    # "预热"，相当于每 ~10ms 就在音频里制造一次相位不连续的瞬态失真，
    # 严重时足以劣化语音的谐波结构、拖累 ASR 识别率（比单纯电平不够更
    # 根本）。改为攒够这么多毫秒的原始 48kHz 样本后再整体重采样一次，
    # 边界瞬态的出现频率从每 ~10ms 一次降到每 ~320ms 一次。
    RESAMPLE_INPUT_CHUNK_MS = 320

    def __init__(self, audio_capture_queue: Optional[Queue] = None,
                 capture_sample_rate: int = 48000, target_sample_rate: int = 16000,
                 audio_player=None, auth_token: Optional[str] = None,
                 allowed_origins: Optional[Set[str]] = None,
                 host: str = "0.0.0.0", port: Optional[int] = None):
        """
        Args:
            audio_capture_queue: AudioCapture 的音频队列（Queue[np.ndarray]），
                                 每个元素为 int16 单声道 ndarray。
                                 如果为 None，则创建独立音频采集。
            capture_sample_rate: 麦克风实际采样率（reSpeaker C48K2Ch = 48000）
            target_sample_rate:  目标输出采样率（Xunfei STT = 16000）
            audio_player: AudioPlayer 实例，用于播放浏览器发来的 TTS 音频。
                          如果为 None，则回退到 sd.play()（可能与已有流冲突）。
        """
        self.host = host
        if port is not None:
            self.WS_PORT = port
        self._audio_queue = audio_capture_queue or Queue(maxsize=100)
        self._capture_rate = capture_sample_rate
        self._target_rate = target_sample_rate
        self._audio_player = audio_player
        self._clients: Set[WebSocketServerProtocol] = set()
        self._server = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._ready_event = threading.Event()
        self._device_id = os.getenv("ROCK5A_DEVICE_ID", socket.gethostname())
        self._auth_token = (
            os.getenv("ROCK5A_WS_TOKEN", "") if auth_token is None else auth_token
        ).strip()
        if allowed_origins is None:
            raw_origins = os.getenv("ROCK5A_ALLOWED_ORIGINS", "").strip()
            self._allowed_origins = {
                origin.strip() for origin in raw_origins.split(",") if origin.strip()
            }
        else:
            self._allowed_origins = set(allowed_origins)
        # v2 客户端必须先发送 tts_meta，再发送 PCM。旧客户端如确需裸二进制
        # TTS，可显式设置 ROCK5A_ALLOW_LEGACY_TTS=1；默认拒绝可避免任意音频注入。
        self._allow_legacy_tts = os.getenv("ROCK5A_ALLOW_LEGACY_TTS", "0") == "1"

        # 统计
        self._frames_sent = 0
        self._bytes_sent = 0
        self._tts_chunks_played = 0
        self._last_frame_ts = 0.0
        self._last_error = ""

    @property
    def running(self) -> bool:
        return self._running

    @property
    def client_count(self) -> int:
        return len(self._clients)

    @property
    def audio_queue(self) -> Queue:
        """暴露音频队列，供外部 AudioCapture 写入"""
        return self._audio_queue

    def start(self):
        """在后台线程中启动 WebSocket 服务器"""
        if not WS_AVAILABLE:
            print("❌ 音频 WS 流启动失败: websockets 未安装")
            print("   请安装: pip3 install websockets")
            return False
        if self._running:
            return True

        self._running = True
        self._ready_event.clear()
        self._last_error = ""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="audio_ws")
        self._thread.start()
        self._ready_event.wait(timeout=2.0)
        return self.running and self._server is not None

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.create_task(self._serve())
        self._loop.create_task(self._stream_loop())
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            self._loop.close()

    async def _serve(self):
        try:
            ssl_context = _build_ssl_context()
            self._server = await websockets.serve(
                self._handler,
                self.host,
                self.WS_PORT,
                max_size=1024 * 1024,
                ping_interval=20,
                ping_timeout=10,
                ssl=ssl_context,
            )
            self._ready_event.set()
            scheme = "wss" if ssl_context else "ws"
            print(f"✅ 音频 WebSocket 流已启动: {scheme}://{self.host}:{self.WS_PORT}")
            logger.info(f"✅ 音频 WebSocket 流已启动: {scheme}://{self.host}:{self.WS_PORT}")
            await self._server.wait_closed()
        except Exception as e:
            print(f"❌ 音频 WS 启动失败: {e}")
            logger.error(f"音频 WS 启动失败: {e}")
            self._last_error = str(e)
            self._running = False
            self._ready_event.set()

    @staticmethod
    def _request_path(ws: WebSocketServerProtocol) -> str:
        path = getattr(ws, "path", None)
        if path:
            return str(path)
        request = getattr(ws, "request", None)
        return str(getattr(request, "path", "") or "")

    @staticmethod
    def _request_origin(ws: WebSocketServerProtocol) -> str:
        headers = getattr(ws, "request_headers", None)
        if headers is None:
            request = getattr(ws, "request", None)
            headers = getattr(request, "headers", None)
        if headers is None:
            return ""
        try:
            return str(headers.get("Origin", "") or "")
        except Exception:
            return ""

    def _authorize(self, ws: WebSocketServerProtocol):
        origin = self._request_origin(ws)
        if self._allowed_origins and origin not in self._allowed_origins:
            return False, "origin_not_allowed"
        if self._auth_token:
            query = parse_qs(urlparse(self._request_path(ws)).query)
            supplied = str((query.get("token") or [""])[0])
            if not hmac.compare_digest(supplied, self._auth_token):
                return False, "invalid_token"
        return True, ""

    async def _handler(self, ws: WebSocketServerProtocol):
        authorized, reason = self._authorize(ws)
        if not authorized:
            logger.warning("拒绝音频 WebSocket 客户端: %s", reason)
            await ws.close(code=1008, reason=reason)
            return

        self._clients.add(ws)
        addr = ws.remote_address or "unknown"
        print(f"🎤 音频客户端连接: {addr} (共 {len(self._clients)} 个)")
        logger.info(f"🎤 音频客户端连接: {addr} (共 {len(self._clients)} 个)")
        pending_tts_meta: Optional[Dict] = None
        try:
            await ws.send(json.dumps({
                "type": "audio_connected",
                "protocol_version": "2.0",
                "device_id": self._device_id,
                "sample_rate": self._target_rate,
                "channels": 1,
                "sample_format": "s16le",
                "pairing_required": bool(self._auth_token),
                "timestamp": time.time(),
            }))
            async for msg in ws:
                if isinstance(msg, str):
                    try:
                        command = json.loads(msg)
                    except json.JSONDecodeError:
                        continue
                    if command.get("type") == "ping":
                        await ws.send(json.dumps({
                            "type": "pong",
                            "id": command.get("id"),
                            "timestamp": time.time(),
                        }))
                    elif command.get("type") == "tts_meta":
                        pending_tts_meta = command
                        await ws.send(json.dumps({
                            "type": "tts_ack",
                            "request_id": command.get("request_id"),
                            "status": "accepted",
                            "timestamp": time.time(),
                        }))
                    continue

                # 处理浏览器发来的 TTS 音频（二进制 PCM）
                if msg and isinstance(msg, bytes):
                    if pending_tts_meta is None and not self._allow_legacy_tts:
                        await ws.send(json.dumps({
                            "type": "tts_ack",
                            "status": "rejected",
                            "reason": "missing_tts_meta",
                            "timestamp": time.time(),
                        }))
                        continue
                    result = await self._play_tts_audio(msg)
                    await ws.send(json.dumps({
                        "type": "tts_ack",
                        "request_id": (pending_tts_meta or {}).get("request_id"),
                        "status": "queued" if result.get("ok") else "error",
                        "chunks": result.get("chunks", 0),
                        "reason": result.get("error", ""),
                        "timestamp": time.time(),
                    }))
                    pending_tts_meta = None
        except Exception as e:
            logger.debug(f"音频客户端异常: {e}")
        finally:
            self._clients.discard(ws)
            print(f"🎤 音频客户端断开: {addr}")
            logger.info(f"🎤 音频客户端断开: {addr}")

    async def _stream_loop(self):
        """从音频队列读取数据，攒批抗混叠重采样后广播到所有客户端"""
        buffer = bytearray()  # 16kHz int16 输出缓冲（切帧用）
        raw_chunks = []       # 48kHz int16 原始样本，攒够 RESAMPLE_INPUT_CHUNK_MS 再重采样
        raw_samples = 0
        raw_chunk_target = int(self._capture_rate * self.RESAMPLE_INPUT_CHUNK_MS / 1000)

        while self._running:
            try:
                # ⚠️ 必须用 get_nowait() 而非 get(timeout=)！
                # queue.get(timeout=) 是阻塞调用，会冻结整个 asyncio 事件循环，
                # 导致 websockets 服务器无法 accept 新连接（WS 8771 无法连入）。
                try:
                    chunk = self._audio_queue.get_nowait()
                except Empty:
                    await asyncio.sleep(0.01)
                    continue

                if chunk is None or len(chunk) == 0:
                    continue

                raw_chunks.append(chunk)
                raw_samples += len(chunk)
                if raw_samples < raw_chunk_target:
                    continue

                # 抗混叠降采样 (48kHz → 16kHz)：对攒够的一整批原始样本做
                # 一次性 resample_poly，而不是对每个 ~10.7ms 的小块各自
                # 独立调用——避免在块边界反复引入滤波器瞬态失真。
                merged = np.concatenate(raw_chunks) if len(raw_chunks) > 1 else raw_chunks[0]
                raw_chunks = []
                raw_samples = 0
                resampled = resample_to_int16(merged,
                                               self._capture_rate,
                                               self._target_rate)

                buffer.extend(resampled.tobytes())

                # 攒够 SAMPLES_PER_FRAME 就发送一帧
                bytes_per_frame = self.SAMPLES_PER_FRAME * 2  # int16 = 2 bytes
                while len(buffer) >= bytes_per_frame:
                    frame = bytes(buffer[:bytes_per_frame])
                    del buffer[:bytes_per_frame]
                    await self._broadcast_frame(frame)

            except Exception as e:
                logger.debug(f"音频流循环异常: {e}")
                await asyncio.sleep(0.1)

    async def _broadcast_frame(self, frame: bytes):
        if not self._clients:
            return
        dead = set()
        for ws in self._clients.copy():
            try:
                await ws.send(frame)
                self._frames_sent += 1
                self._bytes_sent += len(frame)
                self._last_frame_ts = time.time()
            except Exception:
                dead.add(ws)
        self._clients -= dead

    async def _play_tts_audio(self, pcm_bytes: bytes) -> Dict[str, object]:
        """
        播放浏览器发来的 TTS 音频（PCM int16, 16kHz, mono）

        优先通过 AudioPlayer 的 OutputStream 队列播放（避免设备冲突），
        如果没有 audio_player 则回退到 sd.play()。
        """
        try:
            audio = np.frombuffer(pcm_bytes, dtype=np.int16)
            if len(audio) == 0:
                return {"ok": False, "chunks": 0, "error": "empty_audio"}

            duration = len(audio) / 16000

            # ── 优先路径：通过 AudioPlayer 的已有 OutputStream 播放 ──
            # AudioPlayer._play_loop 已打开 sd.OutputStream(device=2, 48kHz)，
            # 如果这里再调 sd.play() 开第二个流，PortAudio 会让其中一个静音。
            # 所以把 TTS 分块塞进 audio_player.audio_queue，复用同一个流。
            if self._audio_player is not None:
                print(f"🔊 播放 TTS (via AudioPlayer): {len(audio)} samples ({duration:.1f}s)")
                chunk_size = self.TTS_CHUNK_SAMPLES
                chunks_sent = 0
                for i in range(0, len(audio), chunk_size):
                    chunk = audio[i:i + chunk_size]
                    try:
                        if not self._audio_player.audio_queue.full():
                            self._audio_player.audio_queue.put(chunk)
                            chunks_sent += 1
                    except Exception as e:
                        print(f"⚠️ TTS 入队失败 (chunk {i//chunk_size}): {e}")
                        break
                print(f"   TTS 已分 {chunks_sent} 块入队 (每块 {chunk_size} samples)")
                self._tts_chunks_played += chunks_sent
                if chunks_sent == 0:
                    return {"ok": False, "chunks": 0, "error": "audio_queue_full"}
                return {"ok": True, "chunks": chunks_sent, "error": ""}

            # ── 回退路径：sd.play()（可能与 AudioPlayer 的流冲突）──
            if not _SD_OK:
                print("⚠️  sounddevice 不可用且无 AudioPlayer，无法播放 TTS 音频")
                return {"ok": False, "chunks": 0, "error": "no_audio_output"}

            output_device = self._find_respeaker_output()
            print(f"🔊 播放 TTS (sd.play 回退): {len(audio)} samples ({duration:.1f}s), 设备: {output_device or '默认'}")

            def play_sync():
                try:
                    sd.play(audio, samplerate=16000, device=output_device)
                    sd.wait()
                except Exception as e:
                    print(f"❌ TTS 播放失败: {e}")

            await asyncio.to_thread(play_sync)
            return {"ok": True, "chunks": 1, "error": ""}

        except Exception as e:
            print(f"❌ TTS 音频处理失败: {e}")
            self._last_error = str(e)
            return {"ok": False, "chunks": 0, "error": str(e)}

    @staticmethod
    def _find_respeaker_output() -> Optional[int]:
        """查找 ReSpeaker 输出设备"""
        if not _SD_OK:
            return None
        try:
            devices = sd.query_devices()
            for i, d in enumerate(devices):
                if d.get('max_output_channels', 0) > 0:
                    name = d.get('name', '')
                    if 'XVF' in name or '3800' in name or 'reSpeaker' in name.lower():
                        return i
        except Exception:
            pass
        return None

    def stop(self):
        self._running = False
        self._ready_event.clear()
        if self._loop and self._loop.is_running():
            async def shutdown():
                clients = list(self._clients)
                for client in clients:
                    try:
                        await client.close(code=1001, reason="server_shutdown")
                    except Exception:
                        pass
                self._clients.clear()
                if self._server:
                    self._server.close()
                    await self._server.wait_closed()

            try:
                future = asyncio.run_coroutine_threadsafe(shutdown(), self._loop)
                future.result(timeout=3)
            except Exception:
                pass
            self._loop.call_soon_threadsafe(self._loop.stop)
        elif self._server:
            self._server.close()
        if self._thread:
            self._thread.join(timeout=3)
        logger.info("音频 WebSocket 流已停止")

    def get_stats(self) -> dict:
        return {
            "running": self.running,
            "clients": self.client_count,
            "frames_sent": self._frames_sent,
            "bytes_sent": self._bytes_sent,
            "tts_chunks_played": self._tts_chunks_played,
            "last_frame_ts": self._last_frame_ts,
            "last_error": self._last_error,
            "sample_rate": self._target_rate,
            "samples_per_frame": self.SAMPLES_PER_FRAME,
        }


if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    # 测试：创建空队列并启动流服务（无实际音频源）
    test_queue = Queue(maxsize=100)
    stream = AudioWSStream(audio_capture_queue=test_queue)

    if not stream.start():
        print("启动失败")
        sys.exit(1)

    print(f"音频流运行在 ws://0.0.0.0:{AudioWSStream.WS_PORT}")
    print("按 Ctrl+C 退出")
    try:
        import time as _t
        while True:
            _t.sleep(1)
    except KeyboardInterrupt:
        stream.stop()
