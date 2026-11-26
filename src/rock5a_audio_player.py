#!/usr/bin/env python3
"""
Rock 5A 音频播放程序（reSpeaker XVF3800 适配版）
接收电脑发送的音频，通过 reSpeaker XVF3800 的 3.5mm/JST 接口或 Rock5A 本机音频输出播放

硬件说明（reSpeaker XVF3800）：
- 3.5mm AUX 输出：连接无源/有源音箱
- JST 接口：直接驱动 5W 喇叭（通过板载 NS4150B 功放）
- 输出通道：USB Audio 设备同时支持音频播放（UAC2.0 双向）
- 若不使用 reSpeaker 输出，可改用 Rock5A 3.5mm 接口（需在 ALSA 中切换默认输出设备）
"""

import socket
import struct
import numpy as np
import sounddevice as sd
from threading import Thread, Event, Lock
from queue import Queue, Empty
import time
import logging
import json
import os

logger = logging.getLogger(__name__)

try:
    from scipy.signal import resample_poly
    _SCIPY_OK = True
except ImportError:
    _SCIPY_OK = False
    logger.warning("scipy 未安装，重采样将使用简单抽取（音质降低）")

# ── 音量配置文件 ──
_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'audio_config.json')


def _load_volume_config() -> float:
    """从配置文件加载音量 (0.0~10.0)，默认 3.0"""
    try:
        with open(_CONFIG_PATH, 'r') as f:
            cfg = json.load(f)
            return float(cfg.get('volume', 3.0))
    except Exception:
        return 3.0


def _save_volume_config(volume: float):
    """保存音量到配置文件"""
    try:
        cfg = {}
        if os.path.exists(_CONFIG_PATH):
            with open(_CONFIG_PATH, 'r') as f:
                cfg = json.load(f)
        cfg['volume'] = float(volume)
        with open(_CONFIG_PATH, 'w') as f:
            json.dump(cfg, f, indent=2)
    except Exception as e:
        logger.warning(f"保存音量配置失败: {e}")


class AudioPlayer:
    """UDP 音频播放器（reSpeaker XVF3800 适配版）"""

    def __init__(self, listen_port: int = 8891, sample_rate: int = 16000,
                 output_device: int = None, use_respeaker_output: bool = False):
        """
        初始化音频播放器

        Args:
            listen_port: UDP 监听端口
            sample_rate: 音频采样率（与发送端一致，reSpeaker 固件固定 16kHz）
            output_device: 指定输出设备索引（None 则自动选择）
            use_respeaker_output: True=优先使用 reSpeaker USB 音频输出，False=使用系统默认输出
        """
        self.listen_port = listen_port
        self.sample_rate = sample_rate
        self.output_device = output_device
        self.use_respeaker_output = use_respeaker_output

        # 音量控制（从配置文件加载，支持运行时修改）
        self._volume = _load_volume_config()
        self._volume_lock = Lock()

        # UDP socket
        self.sock = None

        # 音频缓冲队列
        self.audio_queue = Queue(maxsize=200)

        # 接收和播放线程
        self.receive_thread = None
        self.play_thread = None
        self.running = Event()
        self._playback_observer = None
        self._playback_active = False

        # 统计信息
        self.packets_received = 0
        self.bytes_received = 0
        print(f"✅ 音频播放器初始化: 监听端口={listen_port}, "
              f"采样率={sample_rate}Hz, "
              f"reSpeaker输出={'启用' if use_respeaker_output else '禁用（系统默认）'}, "
              f"音量={self._volume:.1f}x")

    def set_playback_observer(self, observer):
        """Observe playback state without retaining or copying PCM."""
        self._playback_observer = observer

    def _notify_playback(self, active: bool) -> None:
        active = bool(active)
        if active == self._playback_active:
            return
        self._playback_active = active
        if self._playback_observer is None:
            return
        try:
            self._playback_observer({
                "active": active,
                "source": "audio_player_state",
                "timestamp_monotonic": time.monotonic(),
            })
            return
        except Exception as exc:
            logger.debug("Playback observer failed: %s", exc)
            return

    @property
    def volume(self) -> float:
        """当前音量倍数 (0.0~10.0)"""
        return self._volume

    def set_volume(self, vol: float):
        """
        设置音量倍数并保存到配置文件

        Args:
            vol: 音量倍数 (0.0~10.0)，0=静音，1=原始音量，3=默认增益
        """
        vol = max(0.0, min(10.0, float(vol)))
        with self._volume_lock:
            self._volume = vol
        _save_volume_config(vol)
        print(f"🔊 音量设置为 {vol:.1f}x")

    def volume_up(self, step: float = 0.5):
        """音量增加"""
        self.set_volume(self._volume + step)

    def volume_down(self, step: float = 0.5):
        """音量减少"""
        self.set_volume(self._volume - step)

    @staticmethod
    def find_respeaker_output_device() -> int:
        """
        自动查找 reSpeaker XVF3800 输出设备索引
        reSpeaker UAC2.0 固件同时暴露输入和输出通道

        Returns:
            设备索引，未找到返回 None
        """
        devices = sd.query_devices()
        for i, device in enumerate(devices):
            name = device.get('name', '')
            if device['max_output_channels'] > 0 and (
                "XVF" in name or "3800" in name or "reSpeaker" in name or "ReSpeaker" in name
            ):
                return i
        return None

    @staticmethod
    def list_output_devices():
        """
        列出系统中所有可用的音频输出设备。

        打印每个设备的索引、名称、输出通道数和默认采样率，
        并自动标记 reSpeaker XVF3800 设备。
        """
        print("\n可用的音频输出设备:")
        print("=" * 60)
        devices = sd.query_devices()
        for i, device in enumerate(devices):
            if device['max_output_channels'] > 0:
                marker = " 👈 reSpeaker" if (
                    "XVF" in device['name'] or "3800" in device['name'] or
                    "reSpeaker" in device['name'] or "ReSpeaker" in device['name']
                ) else ""
                print(f"{i}: {device['name']}{marker}")
                print(f"   输出通道: {device['max_output_channels']}")
                print(f"   采样率: {device['default_samplerate']} Hz")
        print("=" * 60)

    def start(self):
        """
        启动音频播放器，开始监听和播放音频数据。

        创建 UDP socket 并绑定到监听端口，启动接收线程和播放线程。
        如启用 reSpeaker 输出且未指定设备索引，将自动检测 reSpeaker 输出设备。

        Raises:
            Exception: socket 创建绑定失败或设备不可用时抛出异常。
        """
        if self.running.is_set():
            print("⚠️  音频播放器已在运行")
            return

        try:
            # 自动检测输出设备
            # 即使 use_respeaker_output=False，也尝试自动检测 ReSpeaker（优先使用）
            if self.output_device is None:
                respeaker_out = self.find_respeaker_output_device()
                if respeaker_out is not None:
                    self.output_device = respeaker_out
                    print(f"⚡ 自动检测到 reSpeaker 输出设备，索引: {respeaker_out}")
                elif self.use_respeaker_output:
                    print("⚠️  未找到 reSpeaker 输出设备，使用系统默认输出")

            # 创建 UDP socket
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.sock.bind(('0.0.0.0', self.listen_port))
            self.sock.settimeout(1.0)

            print(f"✅ UDP 音频播放器启动: 0.0.0.0:{self.listen_port}")
            if self.output_device is not None:
                dev_info = sd.query_devices(self.output_device)
                print(f"   输出设备: [{self.output_device}] {dev_info['name']}")
            else:
                print(f"   输出设备: 系统默认")

            # 启动接收线程
            self.running.set()
            self.receive_thread = Thread(target=self._receive_loop, daemon=True)
            self.receive_thread.start()

            # 启动播放线程
            self.play_thread = Thread(target=self._play_loop, daemon=True)
            self.play_thread.start()

            print("✅ 音频播放器就绪")

        except Exception as e:
            print(f"❌ 音频播放器启动失败: {e}")
            raise

    def stop(self):
        """
        停止音频播放器。

        清除运行标志，等待接收线程和播放线程结束，关闭 UDP socket。
        如果播放器未在运行，则直接返回。
        """
        self._notify_playback(False)
        if not self.running.is_set():
            return

        print("停止音频播放器...")
        self.running.clear()

        if self.receive_thread:
            self.receive_thread.join(timeout=2.0)

        if self.play_thread:
            self.play_thread.join(timeout=2.0)

        if self.sock:
            self.sock.close()

        print("✅ 音频播放器已停止")

    def _receive_loop(self):
        """接收循环"""
        print("音频接收线程启动")

        audio_buffer = {}  # 用于重组音频包
        last_packet_time = time.time()
        CHUNK_BYTES = 512  # 256 samples * 2 bytes (int16)

        while self.running.is_set():
            try:
                # 接收 UDP 数据包
                data, addr = self.sock.recvfrom(1024)

                if len(data) < 8:
                    continue

                # 解析数据包头部
                # 格式: "AUDO" (4 bytes) + seq (4 bytes) + audio data
                header = data[:4]
                if header != b'AUDO':
                    continue

                seq = struct.unpack('<I', data[4:8])[0]
                audio_data = data[8:]

                # 存储音频包
                audio_buffer[seq] = audio_data
                last_packet_time = time.time()

                # 更新统计
                self.packets_received += 1
                self.bytes_received += len(data)

                # 防止缓冲区无限增长（内存保护）
                if len(audio_buffer) > 200:
                    audio_buffer.clear()
                    continue

                # 检查是否可以重组完整音频
                # 增大到 40 包（640ms @16kHz），减少小块播放次数，提升音质
                if len(audio_buffer) >= 40:
                    sorted_seqs = sorted(audio_buffer.keys())
                    span = sorted_seqs[-1] - sorted_seqs[0] + 1

                    # 允许最多丢失 4 个包（容忍 UDP 丢包）
                    if span <= len(sorted_seqs) + 4:
                        # 重组音频，丢失的包用静音填充
                        audio_chunks = []
                        for s in range(sorted_seqs[0], sorted_seqs[-1] + 1):
                            if s in audio_buffer:
                                audio_chunks.append(audio_buffer[s])
                            else:
                                audio_chunks.append(b'\x00' * CHUNK_BYTES)

                        complete_audio = b''.join(audio_chunks)
                        audio_array = np.frombuffer(complete_audio, dtype=np.int16)

                        if not self.audio_queue.full():
                            self.audio_queue.put(audio_array)

                        audio_buffer.clear()

            except socket.timeout:
                # 超时清理：2 秒无新数据包则清空残留缓冲
                if audio_buffer and time.time() - last_packet_time > 2.0:
                    audio_buffer.clear()
                continue
            except Exception as e:
                if self.running.is_set():
                    print(f"⚠️  接收错误: {e}")
                    time.sleep(0.1)

    def _play_loop(self):
        """
        播放循环 — 使用 OutputStream 流式播放

        音质优化：
        1. 自动检测设备采样率，16kHz → 48kHz 抗混叠重采样
        2. OutputStream 持续写入 + 缓冲累积，消除块间间隙爆音
        3. tanh 软限幅代替硬 clip，减少大音量时的削波失真
        4. 音量可运行时调节（线程安全），持久化到配置文件
        """
        print("音频播放线程启动")

        # ── 检测设备默认采样率 ──
        play_sr = self.sample_rate
        need_resample = False
        if self.output_device is not None:
            try:
                dev_info = sd.query_devices(self.output_device)
                dev_sr = int(dev_info.get('default_samplerate', self.sample_rate))
                if dev_sr != self.sample_rate:
                    play_sr = dev_sr
                    need_resample = True
                    print(f"   设备采样率: {dev_sr}Hz → 需要重采样 {self.sample_rate}→{dev_sr}Hz")
            except Exception as e:
                print(f"   ⚠️ 无法查询设备采样率: {e}")

        # ── 尝试启动 OutputStream（流式播放，消除块间爆音）──
        stream = None
        try:
            stream = sd.OutputStream(
                samplerate=play_sr,
                device=self.output_device,
                channels=1,
                dtype='int16',
                blocksize=0,  # 自动选择块大小
            )
            stream.start()
            print(f"✅ 流式音频输出已启动 ({play_sr}Hz, 设备: {self.output_device or '默认'})")
        except Exception as e:
            print(f"⚠️  OutputStream 启动失败: {e}，回退到块播放模式")
            stream = None

        # ── 播放缓冲累积器 ──
        # 将多个队列块累积后再写入 stream，减少小块写入导致的缓冲区欠载
        accum = np.array([], dtype=np.int16)
        # 目标累积量：约 50ms 的音频 @ play_sr
        min_write_samples = int(play_sr * 0.05)  # 50ms

        while self.running.is_set():
            try:
                audio_data = self.audio_queue.get(timeout=1.0)

                if audio_data is not None and len(audio_data) > 0:
                    self._notify_playback(True)
                    # 1) 音量增益 + tanh 软限幅（减少硬削波失真）
                    with self._volume_lock:
                        gain = self._volume

                    if gain <= 0:
                        # 静音
                        gained = np.zeros_like(audio_data, dtype=np.int16)
                    else:
                        # 转为 float，施加增益，tanh 软限幅后转回 int16
                        # tanh 在 0 附近线性，大值时平滑饱和，避免硬 clip 的方波失真
                        f = audio_data.astype(np.float32) / 32768.0 * gain
                        f = np.tanh(f) * 32767.0
                        gained = f.astype(np.int16)

                    # 2) 重采样到设备采样率（16kHz → 48kHz）
                    if need_resample:
                        gained = self._resample_int16(gained, self.sample_rate, play_sr)

                    # 3) 累积到缓冲区
                    accum = np.concatenate([accum, gained])

                    # 4) 当缓冲区足够大时写入 stream（减少欠载爆音）
                    if stream is not None and stream.active:
                        while len(accum) >= min_write_samples:
                            # 写入一块
                            chunk = accum[:min_write_samples]
                            accum = accum[min_write_samples:]
                            stream.write(chunk)
                    else:
                        # 回退：块播放
                        audio_float = accum.astype(np.float32) / 32768.0
                        accum = np.array([], dtype=np.int16)
                        sd.play(audio_float, play_sr, device=self.output_device)
                        sd.wait()

            except Empty:
                self._notify_playback(False)
                # 队列空时，如果有残余缓冲且 stream 活跃，写入避免欠载
                if stream is not None and stream.active and len(accum) > 0:
                    try:
                        stream.write(accum)
                        accum = np.array([], dtype=np.int16)
                    except Exception:
                        pass
                continue
            except Exception as e:
                self._notify_playback(False)
                if self.running.is_set():
                    print(f"⚠️  播放错误: {e}")
                    time.sleep(0.1)

        # 清理 stream
        if stream:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._notify_playback(False)

    @staticmethod
    def _resample_int16(audio: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
        """将 int16 PCM 从 sr_in 重采样到 sr_out"""
        from math import gcd
        if sr_in == sr_out or len(audio) == 0:
            return audio
        try:
            if _SCIPY_OK:
                g = gcd(int(sr_in), int(sr_out))
                up = int(sr_out) // g
                down = int(sr_in) // g
                out = resample_poly(audio.astype(np.float64), up, down)
                return np.clip(np.round(out), -32768, 32767).astype(np.int16)
            else:
                # 无 scipy 时简单抽取/插值
                ratio = int(sr_in) / int(sr_out)
                if ratio >= 1:
                    step = max(1, int(round(ratio)))
                    return audio[::step]
                else:
                    # 上采样：线性插值
                    n_out = int(len(audio) * int(sr_out) / int(sr_in))
                    indices = np.linspace(0, len(audio) - 1, n_out)
                    out = np.interp(indices, np.arange(len(audio)), audio.astype(np.float64))
                    return np.clip(np.round(out), -32768, 32767).astype(np.int16)
        except Exception as e:
            logger.error(f"重采样失败: {e}")
            return audio

    def get_stats(self) -> dict:
        """
        获取音频播放器的运行统计信息。

        Returns:
            dict: 包含以下字段的统计字典：
                - packets_received (int): 已接收的 UDP 数据包数量
                - bytes_received (int): 已接收的总字节数
                - queue_size (int): 当前音频缓冲队列中的待播放包数量
                - running (bool): 播放器是否正在运行
                - output_device (int or None): 当前使用的输出设备索引
        """
        return {
            'packets_received': self.packets_received,
            'bytes_received': self.bytes_received,
            'queue_size': self.audio_queue.qsize(),
            'running': self.running.is_set(),
            'output_device': self.output_device
        }


def main():
    """主函数"""
    import argparse

    print("\n" + "=" * 60)
    print("Rock 5A 音频播放器（reSpeaker XVF3800 适配版）")
    print("=" * 60 + "\n")

    parser = argparse.ArgumentParser(description="Rock 5A 音频播放器")
    parser.add_argument("--port", type=int, default=8891, help="UDP 监听端口（默认: 8891）")
    parser.add_argument("--device", type=int, default=None, help="输出设备索引（默认: 自动）")
    parser.add_argument("--respeaker", action="store_true",
                        help="优先使用 reSpeaker USB 音频输出（默认: 系统默认输出）")
    parser.add_argument("--list-devices", action="store_true", help="列出所有输出设备并退出")
    args = parser.parse_args()

    if args.list_devices:
        AudioPlayer.list_output_devices()
        return

    # 创建播放器
    player = AudioPlayer(
        listen_port=args.port,
        sample_rate=16000,
        output_device=args.device,
        use_respeaker_output=args.respeaker
    )

    try:
        # 启动播放器
        player.start()

        print("\n" + "=" * 60)
        print("🔊 等待音频数据...")
        print("提示: 使用 --respeaker 参数可将声音输出到 reSpeaker USB 设备")
        print("      使用 --list-devices 查看所有可用输出设备")
        print("=" * 60 + "\n")

        # 保持运行
        while True:
            time.sleep(1)

            # 定期显示统计
            stats = player.get_stats()
            if stats['packets_received'] > 0:
                print(f"统计: 收到 {stats['packets_received']} 包, "
                      f"{stats['bytes_received']} 字节, "
                      f"队列: {stats['queue_size']}")

    except KeyboardInterrupt:
        print("\n\n正在停止...")
    finally:
        player.stop()


if __name__ == "__main__":
    main()
