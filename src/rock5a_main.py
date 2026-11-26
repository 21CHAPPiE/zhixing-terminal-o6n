#!/usr/bin/env python3
"""
Rock 5A 主程序
完整的独立语音助手系统
功能：
- USB 麦克风音频采集
- 音频播放（3.5mm 输出）
- 视觉手势识别（可选）
"""

import os
import sys
import time
import argparse
from threading import Thread, Event, Lock
from typing import Optional
from dotenv import load_dotenv
from version import collect_runtime_identity, print_runtime_identity
from gesture_ws_payload import build_gesture_ws_payload

import logging
# 无 handler/未调用 basicConfig 时 Python 根 logger 默认级别是 WARNING 且
# 走 logging.lastResort（同样只处理 WARNING+），全仓库遍布的 logger.info/
# logger.debug（包括手势识别主循环的 [FPS] 心跳日志）在 systemd 起的无显示
# 后台服务里因此被静默丢弃，journalctl 里只剩 print() 语句和裸 warnings
# 模块输出，看起来像"手势识别完全没反应"，实际只是日志不可见。
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(name)s] %(levelname)s: %(message)s',
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)

# 导入自定义模块
from audio_capture import AudioCapture
from rock5a_audio_player import AudioPlayer
from gesture_pipeline_mediapipe import GesturePipelineMediaPipe
from gesture_display_overlay import GestureDisplayOverlay
from mode_receiver import ModeReceiver
from mdns_advertiser import MDNSAdvertiser
from audio_ws_stream import AudioWSStream

try:
    import psutil
except ImportError:
    psutil = None

read_npu_load = None  # RK3588 NPU monitor is not part of the O6N production chain.


# PLAN-02: 本地 WebSocket 服务
WS_SERVER_IMPORT_ERROR = None
try:
    # Also support direct invocation via python src/rock5a_main.py.
    repository_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if repository_root not in sys.path:
        sys.path.insert(0, repository_root)
    from apps.cloud_relay.local_ws_server import LocalWSServer
    WS_SERVER_AVAILABLE = True
except ImportError as exc:
    WS_SERVER_AVAILABLE = False
    WS_SERVER_IMPORT_ERROR = exc


class ControlMode:
    """控制模式"""
    AUDIO_ONLY = "audio-only"  # 纯音频播放模式（配合角度传感器使用）
    GESTURE = "gesture"        # 手势识别模式（音频播放 + 视觉手势识别）


class Rock5ASystem:
    """Rock 5A 系统主程序 - 完整的独立语音助手"""

    def __init__(self, control_mode: str = ControlMode.GESTURE,
                 camera_id: int = 11, mic_device: int = None,
                 speaker_device: int = None, use_respeaker_output: bool = None,
                 input_channel: int = None, device_total_channels: int = None,
                 show_display: bool = True, enable_audio_udp: bool = False,
                 use_mediapipe: bool = True):
        """
        初始化 Rock 5A 系统

        Args:
            control_mode: 控制模式 (audio-only 或 gesture)
            camera_id: 摄像头 ID（仅手势模式使用）
            mic_device: 麦克风设备索引（None 则自动检测 reSpeaker）
            speaker_device: 扬声器设备索引（None 则按 use_respeaker_output 决定）
            use_respeaker_output: True=优先使用 reSpeaker USB 输出，None 则读取环境变量
            input_channel: reSpeaker 逻辑通道 (0=Conference, 1=ASR)，None 则读取环境变量
            device_total_channels: reSpeaker 设备总通道数（默认固件=2），None 则读取环境变量
            enable_audio_udp: 启用旧式 AudioCapture UDP 推流到 pc_ip:pc_port
                              (新架构由 AudioWSStream 经 WS 8771 推送音频，默认 False)
        """
        # 加载环境变量
        load_dotenv()

        # Match RuntimeContainer's default; explicit legacy mode remains optional.
        self._runtime_required = os.getenv(
            "COMPETITION_RUNTIME_ENABLED", "true"
        ).strip().lower() in ("true", "1", "yes", "on")
        if self._runtime_required and not WS_SERVER_AVAILABLE:
            raise RuntimeError(
                "生产模式无法导入 LocalWSServer，初始化已中止"
            ) from WS_SERVER_IMPORT_ERROR

        self.control_mode = control_mode
        self.camera_id = camera_id
        self.mic_device = mic_device
        self.speaker_device = speaker_device
        self.show_display = show_display
        self._display_overlay: Optional[GestureDisplayOverlay] = None
        if not use_mediapipe:
            raise ValueError("O6N supports the CPU MediaPipe production backend only")
        self.use_mediapipe = True

        # reSpeaker XVF3800 相关配置（命令行/构造参数优先，否则读取 .env，最后用默认值）
        self.use_respeaker_output = (
            use_respeaker_output if use_respeaker_output is not None
            else os.getenv("USE_RESPEAKER_OUTPUT", "false").lower() in ("1", "true", "yes")
        )
        self.input_channel = (
            input_channel if input_channel is not None
            # 实测（arecord 直接录制分析）：CH1(ASR通道) 比 CH0(Conference通道)
            # 电平低约 17dB，AGC 拉满上限也补不回来——CH0 才是能稳定识别的
            # 通道，默认改为 0。见 test_audio_input.py 里同样的诊断结论。
            else int(os.getenv("RESPEAKER_INPUT_CHANNEL", "0"))
        )
        self.device_total_channels = (
            device_total_channels if device_total_channels is not None
            else int(os.getenv("RESPEAKER_TOTAL_CHANNELS", "2"))
        )

        # 获取电脑 IP（局域网IP，conflict-5：不使用ESP32热点IP段）
        self.pc_ip = os.getenv("PC_IP", "192.168.1.10")

        # 初始化标志
        self.is_running = False
        self._gesture_thread = None
        self._gesture_lock = Lock()
        self._status_thread = None
        self._started_at = time.time()
        self._last_gesture_payload = None
        self._hand_observer = None

        # 手势调试 MJPEG 流（按需编码，仅有 web 观看者时才工作）
        self._debug_stream = None
        try:
            from gesture_debug_stream import GestureDebugStream
            self._debug_stream = GestureDebugStream()
            self._debug_stream.start()
        except Exception as _e:
            print(f"   ⚠️  手势调试流未启动: {_e}")
            self._debug_stream = None

        # 初始化各个模块
        print("\n" + "=" * 60)
        print("Rock 5A 独立语音助手系统初始化")
        print("=" * 60 + "\n")

        # 1. 音频采集器（USB 麦克风，reSpeaker XVF3800 适配）
        print("1. 初始化音频采集器（USB 麦克风）...")
        self.audio_capture = AudioCapture(
            pc_ip=self.pc_ip,
            pc_port=8890,
            sample_rate=48000,
            device_index=self.mic_device,
            input_channel=self.input_channel,
            device_total_channels=self.device_total_channels,
            enable_udp=enable_audio_udp,
        )

        # 2. 音频播放器（reSpeaker XVF3800 输出 或 Rock5A 3.5mm 输出）
        print("2. 初始化音频播放器...")
        self.audio_player = AudioPlayer(
            listen_port=8891,
            sample_rate=16000,
            output_device=self.speaker_device,
            use_respeaker_output=self.use_respeaker_output
        )

        # 3. 手势识别流水线
        self.gesture_pipeline = None

        if self.control_mode == ControlMode.GESTURE:
            print("3. 初始化 MediaPipe 手势识别流水线...")
            self.gesture_pipeline = GesturePipelineMediaPipe(camera_id=self.camera_id)
            # 屏幕手势显示叠加层
            if self.show_display:
                print("   初始化手势显示叠加层...")
                self._display_overlay = GestureDisplayOverlay(audio_player=self.audio_player)
                self.gesture_pipeline.set_frame_callback(
                    self._display_overlay.on_frame
                )
        else:
            print("3. 控制模式: 纯音频播放")
            print("   注意: 不启用视觉手势识别")

        # 4. 模式切换接收器
        print("4. 初始化模式切换接收器...")
        self.mode_receiver = ModeReceiver(listen_port=8894)
        self.mode_receiver.set_mode_callback(self._on_mode_change)

        # 5. 本地 WebSocket 服务（PLAN-02）
        self.ws_server = None
        self.runtime_container = None
        if WS_SERVER_AVAILABLE:
            print("5. 初始化本地 WebSocket 服务...")
            # 创建 RuntimeContainer（生产入口实例化）
            try:
                from src.assistant_runtime.runtime_container import RuntimeContainer
                self.runtime_container = RuntimeContainer()
                self.runtime_container.start()
                if self._runtime_required and not self.runtime_container.enabled:
                    raise RuntimeError("生产模式 RuntimeContainer 未启用")
                print("   RuntimeContainer 已启动 (enabled=%s)" % self.runtime_container.enabled)
            except Exception as e:
                if self._runtime_required:
                    raise RuntimeError(
                        "生产模式 RuntimeContainer 初始化失败，初始化已中止"
                    ) from e
                print(f"   RuntimeContainer 初始化失败（可选）: {e}")
                self.runtime_container = None
            self.ws_server = LocalWSServer(port=8770, runtime_container=self.runtime_container)
        else:
            print("5. WebSocket 服务不可用（websockets 未安装）")
        self.runtime_identity = collect_runtime_identity(
            runtime_container_enabled=bool(
                self.runtime_container and self.runtime_container.enabled
            )
        )
        print_runtime_identity(self.runtime_identity, prefix="[RUNTIME]")

        # 6. mDNS 服务广告（仅当 WS 服务就绪时才发布 — 否则前端会连上一个不存在的 8770）
        print("6. 初始化 mDNS 设备发现...")
        self.mdns_advertiser = MDNSAdvertiser()

        # 7. 音频 WebSocket 流（将 reSpeaker 麦克风音频推送到浏览器）
        #    同时接收浏览器 TTS 音频，通过 audio_player 的 OutputStream 播放
        #    （避免在同一个 reSpeaker 设备上同时打开两个 sd 输出流导致静音）
        print("7. 初始化音频 WebSocket 流...")
        self.audio_ws_stream = AudioWSStream(
            audio_capture_queue=self.audio_capture.audio_queue,
            capture_sample_rate=48000,
            target_sample_rate=16000,
            audio_player=self.audio_player,
        )

        print("\n" + "=" * 60)
        print("✅ 系统初始化完成")
        print("=" * 60 + "\n")

    def start(self):
        """
        启动 Rock 5A 系统，包括音频采集、音频播放、模式接收器和手势控制器。

        启动后主线程将阻塞运行，直到收到 KeyboardInterrupt 或调用 stop()。
        手势控制器（如启用）在独立后台线程中运行。

        Raises:
            Exception: 任一子模块启动失败时打印错误并停止系统。
        """
        try:
            if self._runtime_required and (
                self.ws_server is None
                or self.runtime_container is None
                or not self.runtime_container.enabled
                or not self.ws_server.runtime_ready
            ):
                raise RuntimeError("生产模式 WebSocket/Runtime 未就绪，启动已中止")
            self.is_running = True

            # 启动音频采集器（在独立线程中运行）
            print("启动音频采集器...")
            audio_capture_thread = Thread(target=self.audio_capture.start, daemon=True)
            audio_capture_thread.start()

            # 启动音频播放器
            print("启动音频播放器...")
            self.audio_player.start()

            # 启动模式切换接收器
            print("启动模式切换接收器...")
            self.mode_receiver.start()

            # 启动本地 WebSocket 服务（PLAN-02）
            if self.ws_server:
                print("启动本地 WebSocket 服务...")
                if not self.ws_server.start() or not self._wait_ws_ready():
                    raise RuntimeError("LocalWSServer 未能监听 8770，启动已中止")

            # 启动音频 WebSocket 流
            print("启动音频 WebSocket 流...")
            audio_ws_ready = self.audio_ws_stream.start()
            if not audio_ws_ready:
                print("⚠️  音频 WS 流启动失败！语音输入(STT)将无法工作")
                print("   检查: pip3 install websockets")

            # 所有对外能力尝试启动后再广播设备，避免发现到尚未就绪的终端。
            if self.mdns_advertiser.available:
                ws_ready = self.ws_server is not None and self._wait_ws_ready()
                if ws_ready:
                    print("启动 mDNS 设备发现...")
                    self.mdns_advertiser.start()
                    if not audio_ws_ready:
                        print("⚠️  终端以 gesture-only 降级能力对外广播")
                else:
                    print("⚠️  手势 WS 服务未就绪，跳过 mDNS 广告（否则前端连不上 8770）")

            # 启动手势识别流水线（如果启用）
            if self.gesture_pipeline:
                print("启动手势识别流水线...")
                self._configure_gesture_pipeline()
                self._start_gesture_thread()

            self._start_status_thread()

            print("\n" + "=" * 60)
            print("✅ Rock 5A 系统已启动")
            print("=" * 60)
            print(f"\n本机 IP:    {self._get_my_ip()}")
            print(f"当前模式:   {self.control_mode}")
            print(f"实际运行模式: {self.runtime_identity.run_mode}")
            print(f"WS 端口:    8770 (手势) / 8771 (音频)")
            print()

            if self.gesture_pipeline:
                print("\n手势控制说明:")
                print("- 大拇指朝上: 开启手势识别")
                print("- 胜利(V字): 关闭手势识别")
                print("- 张开手掌: 光标移动")
                print("- 捏合: 点击")
                print("- 握拳: 语音唤醒")
                print("- 挥手: 返回/关闭")
                print("- OK: 确认/语音发送")
                print("- 食指弯曲: 滚轮")

            print("\n💡 提示: 使用 ESP32-C3 Egg 按键可切换模式")
            print("\n按 Ctrl+C 停止系统\n")
            print("=" * 60 + "\n")

            # 主线程：显示手势画面 或 空闲等待
            if self._display_overlay and self.show_display:
                self._display_overlay.show()
            else:
                while self.is_running:
                    time.sleep(1)

        except KeyboardInterrupt:
            print("\n\n正在停止系统...")
        finally:
            self.stop()

    def _on_gesture_for_ws(self, payload: dict):
        """手势回调 → WebSocket 广播。直接透传 pipeline 组装的双手 payload。"""
        payload = build_gesture_ws_payload(payload)
        self._last_gesture_payload = payload
        if not self.ws_server:
            return
        self.ws_server.broadcast("device/rock5a/gesture", payload)

    def set_hand_observer(self, observer):
        """Attach a read-only observer to the single owned gesture pipeline."""
        self._hand_observer = observer
        if self.gesture_pipeline:
            self.gesture_pipeline.set_hand_observer(observer)

    def _configure_gesture_pipeline(self):
        """为新建或重建的手势流水线统一绑定显示与 WebSocket 回调。"""
        if not self.gesture_pipeline:
            return
        backend = getattr(self.gesture_pipeline, "classifier_backend", "rules")
        model_path = getattr(
            self.gesture_pipeline, "classifier_model_path", None)
        print(f"   静态手势分类后端: {backend}")
        if model_path:
            print(f"   手势模型: {model_path}")
        # 帧回调多路分发：本地 OSD 叠加层（若启用）+ 手势调试 MJPEG 流。
        # 两者都是只读消费帧，不影响识别主逻辑。
        frame_sinks = []
        if self._display_overlay:
            frame_sinks.append(self._display_overlay.on_frame)
        if self._debug_stream:
            frame_sinks.append(self._debug_stream.on_frame)
        if frame_sinks:
            def _fan_out(frame, gesture_str="", confidence=0.0, **state):
                for sink in frame_sinks:
                    try:
                        sink(frame, gesture_str, confidence, **state)
                    except Exception:
                        pass
            self.gesture_pipeline.set_frame_callback(_fan_out)
        if self._hand_observer:
            self.gesture_pipeline.set_hand_observer(self._hand_observer)
        if self.ws_server:
            self.gesture_pipeline.set_gesture_callback(self._on_gesture_for_ws)
        else:
            print("⚠️  本地 WS 服务未启动，手势事件只在终端显示")

    def _broadcast_gesture_disabled(self, reason: str):
        payload = build_gesture_ws_payload({
            "right": {"gesture": "无", "x": 0.5, "y": 0.5, "is_active": False},
            "left": {"gesture": "无", "x": 0.5, "y": 0.5, "is_active": False},
            "combined": "none",
            "control_enabled": False,
            "mode": self.control_mode,
            "reason": reason,
            "timestamp": time.time(),
        })
        self._last_gesture_payload = payload
        if self.ws_server:
            self.ws_server.broadcast("device/rock5a/gesture", payload)

    def _start_status_thread(self):
        if self._status_thread and self._status_thread.is_alive():
            return
        self._status_thread = Thread(
            target=self._status_loop,
            daemon=True,
            name="terminal_status",
        )
        self._status_thread.start()

    def _status_loop(self):
        while self.is_running:
            if self.ws_server and self.ws_server.is_running:
                self.ws_server.broadcast(
                    "device/rock5a/status",
                    self._collect_terminal_status(),
                )
            time.sleep(2.0)

    def _collect_terminal_status(self) -> dict:
        capture_stats = self.audio_capture.get_stats()
        player_stats = self.audio_player.get_stats()
        audio_ws_stats = self.audio_ws_stream.get_stats()
        gesture_running = bool(
            self._gesture_thread and self._gesture_thread.is_alive()
        )
        control_enabled = bool(
            getattr(self.gesture_pipeline, "_control_enabled", False)
        ) if self.gesture_pipeline else False
        gesture_fps = float(
            getattr(self.gesture_pipeline, "_fps_val", 0.0)
        ) if self.gesture_pipeline else 0.0

        cpu = None
        memory = None
        if psutil is not None:
            try:
                cpu = float(psutil.cpu_percent(interval=None))
                memory = float(psutil.virtual_memory().percent)
            except Exception:
                pass

        npu = [None, None, None]
        if read_npu_load is not None:
            try:
                npu = read_npu_load()
            except Exception:
                pass

        return {
            "device_id": os.getenv("ROCK5A_DEVICE_ID", os.uname().nodename if hasattr(os, "uname") else "rock5a"),
            "protocol_version": "2.0",
            "application": self.runtime_identity.to_dict(),
            "mode": self.control_mode,
            "uptime_s": max(0, int(time.time() - self._started_at)),
            "camera": {
                "configured": self.gesture_pipeline is not None,
                "running": gesture_running,
                "camera_id": self.camera_id,
            },
            "gesture": {
                "running": gesture_running,
                "control_enabled": control_enabled,
                "fps": round(gesture_fps, 1),
                "classifier_backend": getattr(
                    self.gesture_pipeline, "classifier_backend", "disabled"
                ) if self.gesture_pipeline else "disabled",
                "classifier_model_path": getattr(
                    self.gesture_pipeline, "classifier_model_path", None
                ) if self.gesture_pipeline else None,
                "last": self._last_gesture_payload,
            },
            "audio_capture": capture_stats,
            "audio_ws": audio_ws_stats,
            "speaker": player_stats,
            "control_ws": self.ws_server.get_stats() if self.ws_server else {"running": False},
            "cpu_percent": cpu,
            "memory_percent": memory,
            "npu_percent": npu,
            "pairing_required": bool(os.getenv("ROCK5A_WS_TOKEN", "").strip()),
            "timestamp": time.time(),
        }

    def _get_my_ip(self) -> str:
        """获取本机局域网 IP"""
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.1)
            s.connect(('192.168.1.1', 1))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return '?.?.?.?'

    def _wait_ws_ready(self, timeout: float = 2.0, poll: float = 0.05) -> bool:
        """轮询 ws_server.is_running 直到 timeout。"""
        if not self.ws_server:
            return False
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.ws_server.is_running:
                return True
            time.sleep(poll)
        return self.ws_server.is_running

    def _start_gesture_thread(self):
        """启动手势识别流水线（在后台线程中运行）"""
        with self._gesture_lock:
            if self.gesture_pipeline:
                self._gesture_thread = Thread(
                    target=self.gesture_pipeline.start,
                    daemon=True, name="gesture_pipeline"
                )
                self._gesture_thread.start()
                print("✅ 手势识别流水线已启动")

    def _stop_gesture_thread(self):
        """停止手势识别流水线"""
        with self._gesture_lock:
            if self.gesture_pipeline:
                self.gesture_pipeline.stop()
            if self._gesture_thread:
                self._gesture_thread.join(timeout=5)
                self._gesture_thread = None

    def stop(self):
        """
        停止 Rock 5A 系统，依次关闭所有子模块。

        按顺序停止音频采集器、音频播放器、模式接收器、WebSocket 服务和手势控制器。
        设置 is_running 标志为 False 以终止主循环。
        """
        self.is_running = False

        if self.gesture_pipeline:
            print("停止手势识别流水线...")
            self._broadcast_gesture_disabled("system_stopping")
            self._stop_gesture_thread()

        if self._status_thread and self._status_thread.is_alive():
            self._status_thread.join(timeout=3)
        self._status_thread = None

        print("\n停止音频采集器...")
        self.audio_capture.stop()

        print("停止音频播放器...")
        self.audio_player.stop()

        print("停止模式切换接收器...")
        self.mode_receiver.stop()

        if self.mdns_advertiser:
            self.mdns_advertiser.stop()

        print("停止音频 WebSocket 流...")
        self.audio_ws_stream.stop()

        if self.ws_server:
            print("停止本地 WebSocket 服务...")
            self.ws_server.stop()
        if self.runtime_container:
            self.runtime_container.stop()

        print("\n✅ Rock 5A 系统已停止")

    def _on_mode_change(self, mode: str):
        """
        模式切换回调函数

        Args:
            mode: 新模式 ("gesture" 或 "angle")
        """
        print(f"\n{'='*60}")
        print(f"🔄 收到模式切换命令: {mode}")
        print(f"{'='*60}\n")

        if mode == "gesture":
            if self.control_mode == ControlMode.GESTURE:
                print("⚠️  已经是视觉手势识别模式")
                return

            print("正在切换到视觉手势识别模式...")
            self.control_mode = ControlMode.GESTURE

            if not self.gesture_pipeline:
                print(f"初始化{' MediaPipe' if self.use_mediapipe else ''}手势识别流水线...")
                self.gesture_pipeline = GesturePipelineMediaPipe(camera_id=self.camera_id)
                self._configure_gesture_pipeline()
                self._start_gesture_thread()
                print("✅ 手势识别流水线已启动")

        elif mode == "angle":
            if self.control_mode == ControlMode.AUDIO_ONLY:
                print("⚠️  已经是角度传感器模式")
                return

            print("正在切换到角度传感器模式...")
            self.control_mode = ControlMode.AUDIO_ONLY

            if self.gesture_pipeline:
                print("停止手势识别流水线...")
                self._broadcast_gesture_disabled("mode_angle")
                self._stop_gesture_thread()
                self.gesture_pipeline = None
                print("✅ 手势识别流水线已停止")

        print(f"\n✅ 模式切换完成: {self.control_mode}\n")


def main():
    """主函数"""
    parser = argparse.ArgumentParser(description="Rock 5A 系统主程序")

    parser.add_argument(
        "--mode",
        type=str,
        choices=["audio-only", "gesture"],
        default="gesture",
        help="控制模式: audio-only (纯音频播放，配合角度传感器) 或 gesture (手势识别)"
    )

    parser.add_argument(
        "--camera",
        type=int,
        required=True,
        help="实际 USB 摄像头节点编号；按本机枚举选择"
    )

    parser.add_argument(
        "--pc-ip",
        type=str,
        default=None,
        help="电脑 IP 地址（默认: 从 .env 读取或 192.168.1.10）"
    )

    parser.add_argument(
        "--mic-device",
        type=int,
        default=None,
        help="USB 麦克风设备索引（默认: 自动检测 reSpeaker 设备）"
    )

    parser.add_argument(
        "--speaker-device",
        type=int,
        default=None,
        help="音频输出设备索引（默认: 按 --use-respeaker-output 自动选择或使用系统默认）"
    )

    parser.add_argument(
        "--use-respeaker-output",
        action="store_true",
        default=None,
        help="使用 reSpeaker XVF3800 的 USB 音频输出（3.5mm/JST），不指定则读取 .env 或默认系统输出"
    )

    parser.add_argument(
        "--input-channel",
        type=int,
        default=None,
        choices=[0, 1],
        help="reSpeaker 逻辑通道: 0=Conference（会议降噪），1=ASR（语音识别优化，默认）"
    )

    parser.add_argument(
        "--device-total-channels",
        type=int,
        default=None,
        help="reSpeaker 设备总通道数（默认固件=2，6通道固件=6）"
    )

    parser.add_argument(
        "--list-audio-devices",
        action="store_true",
        help="列出所有音频输入/输出设备后退出（用于排查 reSpeaker 设备索引）"
    )

    parser.add_argument(
        "--no-display",
        action="store_true",
        help="禁用屏幕手势显示（无头模式，不弹出 OpenCV 窗口）"
    )

    parser.add_argument(
        "--audio-udp",
        action="store_true",
        help="同时启用旧式 AudioCapture UDP 推流 pc_ip:8890 (新架构已用 WS 8771，默认关闭)"
    )

    parser.add_argument(
        "--use-mediapipe",
        action="store_true",
        default=True,
        help="O6N 生产后端：CPU MediaPipe（兼容原命令行）"
    )

    args = parser.parse_args()

    # 仅列出设备后退出
    if args.list_audio_devices:
        AudioCapture().list_devices()
        AudioPlayer.list_output_devices()
        return

    # 设置电脑 IP（如果提供）
    if args.pc_ip:
        os.environ["PC_IP"] = args.pc_ip

    print("\n" + "=" * 60)
    print("Rock 5A 多模态智能交互系统")
    print("=" * 60)
    print_runtime_identity(collect_runtime_identity())

    # 创建并启动系统
    system = Rock5ASystem(
        control_mode=args.mode,
        camera_id=args.camera,
        mic_device=args.mic_device,
        speaker_device=args.speaker_device,
        use_respeaker_output=args.use_respeaker_output,
        input_channel=args.input_channel,
        device_total_channels=args.device_total_channels,
        show_display=not args.no_display,
        enable_audio_udp=args.audio_udp,
        use_mediapipe=args.use_mediapipe,
    )

    system.start()


if __name__ == "__main__":
    main()
