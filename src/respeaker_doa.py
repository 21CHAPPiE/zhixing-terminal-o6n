"""
reSpeaker Flex XVF3800 DoA (Direction of Arrival) 读取模块
通过 USB vendor control transfer 直接读取声源方向角度

不依赖 xvf_host.py，内嵌最小 USB 控制传输逻辑。
不需要 claim 任何 interface，直接发 ctrl_transfer 到设备端点0。

用法：
    # 独立运行（持续打印 DoA）
    python3 src/respeaker_doa.py

    # 集成到其他模块
    from respeaker_doa import ReSpeakerDoA
    doa = ReSpeakerDoA()
    if doa.open():
        angle, speech = doa.read()  # angle: 0-359度, speech: 是否检测到人声
        doa.close()
"""

import struct
import threading
import time
from typing import Optional, Tuple, Callable
import logging

logger = logging.getLogger(__name__)

# reSpeaker USB VID
RESPEAKER_VID = 0x2886

# DOA_VALUE 命令参数（来自 reSpeaker SDK）
DOA_RESID = 20
DOA_CMDID = 0x80 | 18   # read flag = 0x80
DOA_LENGTH = 5          # 1 status + 4 bytes payload

# USB control transfer type
CTRL_IN = 0x80 | 0x40 | 0x00  # IN | VENDOR | DEVICE


class ReSpeakerDoA:
    """
    reSpeaker Flex XVF3800 声源方向读取器

    通过 USB vendor control transfer 直接查询 DOA_VALUE 寄存器。
    无需 claim interface，与 USB Audio 驱动共存。
    """

    def __init__(self, vid: int = RESPEAKER_VID, pid: int = None):
        self.vid = vid
        self.pid = pid
        self._dev = None
        self._lock = threading.Lock()

        # 最新读取结果
        self.doa_angle: int = 0       # 0-359 度
        self.speech_detected: bool = False

        # 后台轮询线程
        self._poll_thread: Optional[threading.Thread] = None
        self._running = threading.Event()
        self._callback: Optional[Callable] = None

    def open(self) -> bool:
        """连接 reSpeaker 设备。返回 True 表示成功。"""
        try:
            import usb.core
        except ImportError:
            logger.error("pyusb 未安装，请运行: pip install pyusb --break-system-packages")
            return False

        devices = list(usb.core.find(find_all=True, idVendor=self.vid) or [])
        if not devices:
            logger.warning(f"未找到 reSpeaker 设备 (VID=0x{self.vid:04x})")
            return False

        if self.pid is not None:
            devices = [d for d in devices if d.idProduct == self.pid]
            if not devices:
                logger.warning(f"未找到 PID=0x{self.pid:04x} 的设备")
                return False

        devices.sort(key=lambda d: getattr(d, 'idProduct', 0))
        self._dev = devices[0]
        logger.info(f"已连接 reSpeaker: VID=0x{self._dev.idVendor:04x} PID=0x{self._dev.idProduct:04x}")
        return True

    def close(self):
        """释放设备连接。"""
        self.stop_polling()
        self._dev = None

    def read(self) -> Tuple[int, bool]:
        """
        读取一次 DoA 值。

        Returns:
            (angle, speech_detected)
            angle: 声源方向角度 (0-359)
            speech_detected: 是否检测到人声
        """
        if self._dev is None:
            return 0, False

        try:
            with self._lock:
                response = self._dev.ctrl_transfer(
                    CTRL_IN, 0,
                    DOA_CMDID, DOA_RESID,
                    DOA_LENGTH,
                    timeout=1000
                )
            raw = response.tolist()
            # raw[0] = status, raw[1]+raw[2]*256 = angle, raw[3] = speech_detected
            angle = raw[1] + raw[2] * 256
            speech = bool(raw[3])
            self.doa_angle = angle
            self.speech_detected = speech
            return angle, speech
        except Exception as e:
            logger.debug(f"DoA 读取失败: {e}")
            return self.doa_angle, self.speech_detected

    def start_polling(self, interval: float = 0.2,
                      callback: Optional[Callable[[int, bool], None]] = None):
        """
        启动后台轮询线程，持续更新 doa_angle / speech_detected。

        Args:
            interval: 轮询间隔（秒）
            callback: 可选回调 callback(angle, speech_detected)
        """
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._callback = callback
        self._running.set()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, args=(interval,), daemon=True, name="respeaker-doa"
        )
        self._poll_thread.start()
        logger.info(f"DoA 轮询已启动（间隔 {interval*1000:.0f}ms）")

    def stop_polling(self):
        """停止后台轮询线程。"""
        self._running.clear()
        if self._poll_thread:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None

    def _poll_loop(self, interval: float):
        while self._running.is_set():
            angle, speech = self.read()
            if self._callback:
                try:
                    self._callback(angle, speech)
                except Exception as e:
                    logger.debug(f"DoA callback error: {e}")
            time.sleep(interval)


class ReSpeakerDoAMQTT(ReSpeakerDoA):
    """
    扩展版：读取 DoA 并发布到本地 MQTT (local/audio/doa)

    消息格式 (JSON):
    {
        "angle": 91,
        "speech_detected": true,
        "timestamp": 1719123456.789
    }
    """

    MQTT_TOPIC = "local/audio/doa"

    def __init__(self, mqtt_host: str = "192.168.4.2", mqtt_port: int = 1883,
                 vid: int = RESPEAKER_VID, pid: int = None):
        super().__init__(vid=vid, pid=pid)
        self.mqtt_host = mqtt_host
        self.mqtt_port = mqtt_port
        self._mqtt_client = None

    def open(self) -> bool:
        ok = super().open()
        if ok:
            self._connect_mqtt()
        return ok

    def _connect_mqtt(self):
        try:
            import paho.mqtt.client as mqtt
            self._mqtt_client = mqtt.Client(client_id="respeaker_doa")
            self._mqtt_client.connect(self.mqtt_host, self.mqtt_port, keepalive=60)
            self._mqtt_client.loop_start()
            logger.info(f"MQTT 已连接: {self.mqtt_host}:{self.mqtt_port}")
        except Exception as e:
            logger.warning(f"MQTT 连接失败（DoA 数据将不会发布）: {e}")
            self._mqtt_client = None

    def _publish_doa(self, angle: int, speech: bool):
        if self._mqtt_client is None:
            return
        import json
        payload = json.dumps({
            "angle": angle,
            "speech_detected": speech,
            "timestamp": time.time()
        })
        try:
            self._mqtt_client.publish(self.MQTT_TOPIC, payload, qos=0)
        except Exception as e:
            logger.debug(f"MQTT 发布失败: {e}")

    def start_polling(self, interval: float = 0.2, callback=None):
        def _combined(angle, speech):
            self._publish_doa(angle, speech)
            if callback:
                callback(angle, speech)
        super().start_polling(interval=interval, callback=_combined)

    def close(self):
        if self._mqtt_client:
            self._mqtt_client.loop_stop()
            self._mqtt_client.disconnect()
        super().close()


# ── 独立运行入口 ──────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description="reSpeaker Flex DoA 读取工具")
    parser.add_argument("--interval", type=float, default=0.5, help="轮询间隔（秒）")
    parser.add_argument("--mqtt", action="store_true", help="同时发布到本地 MQTT")
    parser.add_argument("--mqtt-host", default="192.168.4.2", help="MQTT Broker IP")
    parser.add_argument("--mqtt-port", type=int, default=1883, help="MQTT Broker 端口")
    args = parser.parse_args()

    if args.mqtt:
        doa = ReSpeakerDoAMQTT(mqtt_host=args.mqtt_host, mqtt_port=args.mqtt_port)
    else:
        doa = ReSpeakerDoA()

    if not doa.open():
        print("❌ 无法打开 reSpeaker 设备")
        exit(1)

    print(f"✅ reSpeaker DoA 读取中（间隔 {args.interval}s），Ctrl+C 退出")
    if args.mqtt:
        print(f"   MQTT 发布到: {args.mqtt_host}:{args.mqtt_port}/local/audio/doa")
    print()

    try:
        while True:
            angle, speech = doa.read()
            indicator = "🔊 说话中" if speech else "🔇 静音"
            bar_pos = int(angle / 360 * 40)
            bar = "·" * bar_pos + "▲" + "·" * (39 - bar_pos)
            print(f"\r[{bar}] {angle:3d}°  {indicator}    ", end="", flush=True)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        doa.close()
