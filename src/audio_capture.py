"""
Rock 5A 音频采集模块
适配 Seeed reSpeaker XVF3800 USB 4-Mic Array
通过 UAC2.0 采集处理后的单路语音音频，并通过 UDP 发送到电脑

硬件说明（reSpeaker XVF3800 USB 固件）：
- USB UAC2.0 标准音频设备，16kHz 采样率，32位深度
- 默认2通道固件：CH0=Conference（会议降噪），CH1=ASR（语音识别优化）
- 板载 XMOS XVF3800 完成 AEC/AGC/波束成形/降噪，CPU 侧无需额外处理
- 本模块默认取 CH1（ASR通道，更适合语音指令识别场景）
"""

import socket
import struct
import numpy as np
import sounddevice as sd
from threading import Thread, Event
from queue import Queue
import time


class AudioCapture:
    """USB 麦克风音频采集器（reSpeaker XVF3800 适配版）"""

    # reSpeaker XVF3800 USB固件通道定义（2通道模式）
    CHANNEL_CONFERENCE = 0  # 会议/通话降噪通道
    CHANNEL_ASR = 1         # 语音识别优化通道（推荐用于语音指令场景）

    def __init__(self, pc_ip: str = "192.168.1.10", pc_port: int = 8890,
                 sample_rate: int = 48000, device_index: int = None,
                 input_channel: int = CHANNEL_ASR, device_total_channels: int = 2,
                 enable_udp: bool = False):
        """
        初始化音频采集器

        Args:
            pc_ip: 电脑 IP 地址
            pc_port: 电脑接收端口
            sample_rate: 采样率（reSpeaker XVF3800 USB固件固定为16000）
            device_index: 音频设备索引（None 则使用默认设备，建议显式指定 reSpeaker 设备）
            input_channel: 从设备多通道中选取的逻辑通道（0=Conference, 1=ASR）
            device_total_channels: 设备实际总通道数（reSpeaker XVF3800 默认固件=2，6通道固件=6）
            enable_udp: 是否启用旧式 UDP 推流到 pc_ip:pc_port (默认关闭)。
                        新架构由 AudioWSStream 通过 WS 8771 推送音频到 PC，无需该 socket。
        """
        self.pc_ip = pc_ip
        self.pc_port = pc_port
        self.sample_rate = sample_rate
        self.device_index = device_index
        self.input_channel = input_channel
        self.device_total_channels = device_total_channels
        self.enable_udp = enable_udp

        # UDP socket (仅在启用旧式 UDP 推流时创建，节省资源、避免占端口)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if enable_udp else None

        # 音频缓冲队列
        self.audio_queue = Queue(maxsize=100)

        # 发送线程
        self.send_thread = None
        self.running = Event()

        # 统计信息
        self.packets_sent = 0
        self.bytes_sent = 0

        # 数据包序号
        self.packet_seq = 0

        print(f"✅ 音频采集器初始化: 采集→audio_queue "
              f"(WS 路径); 旧 UDP→{pc_ip}:{pc_port} "
              f"{'启用' if enable_udp else '已关闭'}"
              f"  设备通道数={device_total_channels}, 取通道={input_channel}")

    def list_devices(self):
        """
        列出系统中所有可用的音频输入设备。

        打印每个设备的索引、名称、输入通道数和默认采样率，
        并自动标记疑似 reSpeaker XVF3800 的设备。
        """
        print("\n可用的音频设备:")
        print("=" * 60)
        devices = sd.query_devices()
        for i, device in enumerate(devices):
            if device['max_input_channels'] > 0:
                marker = " 👈 疑似 reSpeaker" if "XVF" in device['name'] or "3800" in device['name'] else ""
                print(f"{i}: {device['name']}{marker}")
                print(f"   输入通道: {device['max_input_channels']}")
                print(f"   采样率: {device['default_samplerate']} Hz")
        print("=" * 60)

    @staticmethod
    def find_respeaker_device() -> int:
        """
        自动查找 reSpeaker XVF3800 设备索引
        匹配设备名中含 "XVF" 或 "3800" 或 "reSpeaker" 的输入设备

        Returns:
            设备索引，未找到返回 None
        """
        devices = sd.query_devices()
        for i, device in enumerate(devices):
            name = device.get('name', '')
            if device['max_input_channels'] > 0 and (
                "XVF" in name or "3800" in name or "reSpeaker" in name or "ReSpeaker" in name
            ):
                return i
        return None

    def start(self):
        """
        启动音频采集和 UDP 发送。

        自动检测 reSpeaker 设备（如未指定 device_index），按设备总通道数打开音频流，
        从多通道数据中提取指定逻辑通道，通过 UDP 发送到电脑端。
        启动后阻塞当前线程直到调用 stop() 或发生异常。

        Raises:
            Exception: 音频流打开失败或设备不可用时抛出异常。
        """
        if self.running.is_set():
            print("⚠️  音频采集器已在运行")
            return

        try:
            # 启动发送线程 (仅当启用 UDP 推流时)
            self.running.set()
            if self.enable_udp:
                self.send_thread = Thread(target=self._send_loop, daemon=True)
                self.send_thread.start()

            # 启动音频流
            print(f"🎤 启动音频采集...")
            if self.device_index is not None:
                print(f"   使用设备: {self.device_index}")
            else:
                auto_idx = self.find_respeaker_device()
                if auto_idx is not None:
                    print(f"   ⚡ 自动检测到 reSpeaker 设备，索引: {auto_idx}")
                    self.device_index = auto_idx
                else:
                    print(f"   ⚠️  未自动检测到 reSpeaker 设备，使用系统默认输入设备")

            # 重要：reSpeaker XVF3800 暴露为多通道设备（默认2通道）
            # 必须按设备总通道数打开流，再从中提取所需的单一逻辑通道
            with sd.InputStream(
                device=self.device_index,
                channels=self.device_total_channels,
                samplerate=self.sample_rate,
                dtype=np.int16,
                blocksize=512,
                callback=self._audio_callback
            ):
                print(f"✅ 音频采集已启动: {self.sample_rate} Hz, "
                      f"设备{self.device_total_channels}通道 → 提取通道{self.input_channel}")

                # 保持运行
                while self.running.is_set():
                    time.sleep(0.1)

        except Exception as e:
            print(f"❌ 音频采集启动失败: {e}")
            print("   提示: 请确认 reSpeaker XVF3800 已通过 USB 连接，且 device_total_channels 与实际固件通道数一致")
            raise
        finally:
            self.stop()

    def stop(self):
        """
        停止音频采集和 UDP 发送。

        清除运行标志，等待发送线程结束，关闭 UDP socket。
        如果采集器未在运行，则直接返回。
        """
        if not self.running.is_set():
            return

        print("停止音频采集...")
        self.running.clear()

        if self.send_thread:
            self.send_thread.join(timeout=2.0)

        if self.sock is not None:
            self.sock.close()
        print("✅ 音频采集已停止")

    def _audio_callback(self, indata, frames, time_info, status):
        """
        音频采集回调函数

        Args:
            indata: 输入音频数据，shape=(frames, device_total_channels)
            frames: 帧数
            time_info: 时间信息
            status: 状态
        """
        if status:
            print(f"⚠️  音频采集状态: {status}")

        # 从多通道数据中提取目标逻辑通道，得到单声道数据（1D）
        if indata.ndim == 2 and indata.shape[1] > 1:
            channel_idx = min(self.input_channel, indata.shape[1] - 1)
            mono_data = indata[:, channel_idx].copy()  # 1D: (frames,)
        else:
            mono_data = indata.ravel().copy()  # 确保 1D

        # 将音频数据放入队列
        if not self.audio_queue.full():
            self.audio_queue.put(mono_data)

    def _send_loop(self):
        """发送循环"""
        print("音频发送线程启动")

        while self.running.is_set():
            try:
                # 从队列获取音频数据
                audio_data = self.audio_queue.get(timeout=1.0)

                # 发送音频数据
                self._send_audio_packet(audio_data)

            except Exception as e:
                if self.running.is_set():
                    # print(f"⚠️  发送错误: {e}")
                    time.sleep(0.1)

    def _send_audio_packet(self, audio_data: np.ndarray):
        """
        发送音频数据包

        Args:
            audio_data: 音频数据（单通道）
        """
        # 未启用旧式 UDP 推流 → short-circuit，避免 sendto 失败
        if not self.enable_udp or self.sock is None:
            return
        # 分包发送（每包 256 个采样点）
        samples_per_packet = 256
        total_samples = len(audio_data)

        for i in range(0, total_samples, samples_per_packet):
            end = min(i + samples_per_packet, total_samples)
            chunk = audio_data[i:end]

            # 构建数据包
            # 格式: "AUDI" (4 bytes) + seq (4 bytes) + audio data
            packet = bytearray()
            packet.extend(b'AUDI')
            packet.extend(struct.pack('<I', self.packet_seq))
            packet.extend(chunk.tobytes())

            # 发送 UDP
            try:
                self.sock.sendto(packet, (self.pc_ip, self.pc_port))
                self.packets_sent += 1
                self.bytes_sent += len(packet)
                self.packet_seq += 1
            except Exception as e:
                print(f"❌ UDP 发送失败: {e}")

    def get_stats(self) -> dict:
        """
        获取音频采集器的运行统计信息。

        Returns:
            dict: 包含以下字段的统计字典：
                - packets_sent (int): 已发送的 UDP 数据包数量
                - bytes_sent (int): 已发送的总字节数
                - queue_size (int): 当前音频缓冲队列中的待发送包数量
                - running (bool): 采集器是否正在运行
        """
        return {
            'packets_sent': self.packets_sent,
            'bytes_sent': self.bytes_sent,
            'queue_size': self.audio_queue.qsize(),
            'running': self.running.is_set()
        }


if __name__ == "__main__":
    # 测试代码
    import sys

    print("Rock 5A 音频采集测试（reSpeaker XVF3800 适配版）")
    print("=" * 60)

    # 创建采集器
    capture = AudioCapture()

    # 列出设备
    capture.list_devices()

    # 获取设备索引（可选）
    device_index = None
    if len(sys.argv) > 1:
        device_index = int(sys.argv[1])
        print(f"\n使用设备: {device_index}")

    # 设置设备
    if device_index is not None:
        capture.device_index = device_index

    try:
        # 启动采集
        capture.start()

    except KeyboardInterrupt:
        print("\n\n正在停止...")
    finally:
        capture.stop()
