#!/usr/bin/env python3
"""
模式切换接收器（MQTT + UDP 双模式兼容版）

接收来自 ESP32-C3-Egg 的模式切换命令，支持两种通道：
  1. MQTT 订阅 system/command/mode（优先）
  2. UDP 监听 8894 端口（向后兼容，同时保留）

当任意通道收到合法的模式切换命令，都会触发同一个回调函数。
"""

import socket
import json
import logging
from threading import Thread, Event
from typing import Optional, Callable

logger = logging.getLogger(__name__)


class ModeReceiver:
    """模式切换命令接收器：MQTT（主）+ UDP 8894（备用）双通道"""

    def __init__(self, listen_port: int = 8894):
        """
        初始化模式接收器

        Args:
            listen_port: UDP 监听端口（向后兼容）
        """
        self.listen_port = listen_port

        # UDP socket（向后兼容）
        self._udp_sock = None
        self._udp_thread: Optional[Thread] = None

        # MQTT 客户端（主通道）
        self._mqtt_client = None
        self._mqtt_thread: Optional[Thread] = None

        # 通用运行标志
        self.running = Event()

        # 模式切换回调
        self.mode_callback: Optional[Callable] = None

    def set_mode_callback(self, callback: Callable):
        """
        设置模式切换回调函数

        Args:
            callback: fn(mode: str) -> None，mode 为 "gesture" 或 "angle"
        """
        self.mode_callback = callback

    # ─────────────────────── 生命周期 ───────────────────────

    def start(self, mqtt_broker_host: str = "127.0.0.1", mqtt_broker_port: int = 1883):
        """
        启动双通道接收

        Args:
            mqtt_broker_host: MQTT Broker 地址
            mqtt_broker_port: MQTT Broker TCP 端口
        """
        if self.running.is_set():
            logger.warning("⚠️  模式接收器已在运行")
            return

        self.running.set()

        # 启动 MQTT 主通道
        self._start_mqtt(mqtt_broker_host, mqtt_broker_port)

        # 启动 UDP 备用通道
        self._start_udp()

    def _start_mqtt(self, host: str, port: int):
        """启动 MQTT 订阅（在后台线程运行）"""
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            logger.warning("⚠️  paho-mqtt 未安装，跳过 MQTT 通道")
            return

        def mqtt_thread():
            client = mqtt.Client(client_id="rock5a_mode_receiver", protocol=mqtt.MQTTv5)
            self._mqtt_client = client

            def on_connect(c, userdata, flags, rc, properties=None):
                if rc == 0:
                    c.subscribe("system/command/mode", qos=1)
                    logger.info("✅ Rock5A MQTT 模式接收器已连接并订阅 system/command/mode")
                else:
                    logger.error(f"❌ Rock5A MQTT 连接失败 rc={rc}")

            def on_message(c, userdata, msg):
                try:
                    payload = json.loads(msg.payload.decode("utf-8"))
                    mode = payload.get("mode")
                    if mode in ("gesture", "angle"):
                        logger.info(f"📥 [MQTT] 收到模式切换: {mode}")
                        self._dispatch_mode(mode)
                except Exception as e:
                    logger.error(f"MQTT 模式消息解析失败: {e}")

            client.on_connect = on_connect
            client.on_message = on_message

            try:
                client.connect(host, port, keepalive=60)
                while self.running.is_set():
                    client.loop(timeout=0.5)
            except Exception as e:
                logger.error(f"Rock5A MQTT 运行异常: {e}")
            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass

        self._mqtt_thread = Thread(target=mqtt_thread, daemon=True, name="ModeReceiverMQTT")
        self._mqtt_thread.start()

    def _start_udp(self):
        """启动 UDP 监听（向后兼容）"""
        try:
            self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._udp_sock.bind(("0.0.0.0", self.listen_port))
            self._udp_sock.settimeout(1.0)
            logger.info(f"✅ UDP 模式接收器启动（兼容模式）: 0.0.0.0:{self.listen_port}")
        except Exception as e:
            logger.error(f"❌ UDP 模式接收器启动失败: {e}")
            return

        self._udp_thread = Thread(
            target=self._udp_receive_loop, daemon=True, name="ModeReceiverUDP"
        )
        self._udp_thread.start()

    def stop(self):
        """
        停止所有模式接收通道。

        清除运行标志，等待 MQTT 和 UDP 接收线程结束，关闭 UDP socket。
        如果接收器未在运行，则直接返回。
        """
        if not self.running.is_set():
            return

        logger.info("停止模式接收器...")
        self.running.clear()

        if self._mqtt_thread:
            self._mqtt_thread.join(timeout=2.0)

        if self._udp_thread:
            self._udp_thread.join(timeout=2.0)

        if self._udp_sock:
            try:
                self._udp_sock.close()
            except Exception:
                pass

        logger.info("✅ 模式接收器已停止")

    # ─────────────────────── 内部逻辑 ───────────────────────

    def _dispatch_mode(self, mode: str):
        """统一分发模式切换命令到回调"""
        if self.mode_callback:
            self.mode_callback(mode)
        else:
            logger.warning("⚠️  未设置模式切换回调函数")

    def _udp_receive_loop(self):
        """UDP 接收循环（向后兼容 ESP32-C3 Egg 旧固件）"""
        logger.info("UDP 模式接收线程启动")

        while self.running.is_set():
            try:
                data, addr = self._udp_sock.recvfrom(1024)
                if not data:
                    continue

                try:
                    command = json.loads(data.decode("utf-8"))
                    if command.get("type") == "mode_switch":
                        mode = command.get("mode")
                        if mode in ("gesture", "angle"):
                            logger.info(f"📥 [UDP] 收到模式切换: {mode} (来自 {addr[0]})")
                            self._dispatch_mode(mode)
                        else:
                            logger.warning(f"⚠️  无效的模式值: {mode}")
                except json.JSONDecodeError:
                    logger.warning(f"⚠️  无法解析 UDP JSON 命令: {data}")

            except socket.timeout:
                continue
            except Exception as e:
                if self.running.is_set():
                    logger.error(f"⚠️  UDP 接收错误: {e}")


if __name__ == "__main__":
    import time
    logging.basicConfig(level=logging.INFO)

    def on_mode_change(mode: str):
        print(f"✅ 模式已切换到: {mode}")

    receiver = ModeReceiver(listen_port=8894)
    receiver.set_mode_callback(on_mode_change)
    receiver.start()

    print("等待模式切换命令（MQTT + UDP）...")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n停止测试")
    finally:
        receiver.stop()
