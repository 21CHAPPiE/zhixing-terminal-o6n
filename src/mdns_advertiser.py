#!/usr/bin/env python3
"""
mdns_advertiser.py — Rock5a LAN 设备发现（mDNS/DNS-SD）
通过 avahi-publish-service 子进程发布 _rock5a._tcp 服务，
让 PC 在局域网中自动发现 Rock5a。

依赖: avahi-daemon, avahi-utils
安装: sudo apt install avahi-daemon avahi-utils
"""

import logging
import os
import socket
import subprocess
import time
from typing import Optional

logger = logging.getLogger(__name__)


class MDNSAdvertiser:
    """
    通过 avahi-publish-service 子进程发布 mDNS 服务。

    发布服务: _rock5a._tcp on port 8770
    TXT 记录:
        name=Rock5A
        gesture_ws_port=8770
        audio_ws_port=8771
        protocol_version=2.0
        device_id=<stable terminal id>
    """

    SERVICE_NAME = "Rock5A Gesture & Voice"
    SERVICE_TYPE = "_rock5a._tcp"
    SERVICE_PORT = 8770

    TXT_RECORDS = {
        "name": "Rock5A",
        "gesture_ws_port": "8770",
        "audio_ws_port": "8771",
        "protocol_version": "2.0",
        "capabilities": "gesture,audio,tts,status",
    }

    def __init__(self, service_name: Optional[str] = None):
        self._service_name = service_name or self.SERVICE_NAME
        self._txt_records = {
            **self.TXT_RECORDS,
            "device_id": os.getenv("ROCK5A_DEVICE_ID", socket.gethostname()),
            "pairing_required": "true" if os.getenv("ROCK5A_WS_TOKEN", "").strip() else "false",
        }
        self._proc: Optional[subprocess.Popen] = None
        self._running = False
        self._available = self._check_avahi_available()

    @staticmethod
    def _check_avahi_available() -> bool:
        """Check if avahi-publish-service is available on PATH."""
        try:
            result = subprocess.run(
                ["which", "avahi-publish-service"],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode != 0:
                logger.warning("avahi-publish-service 未找到，请安装: sudo apt install avahi-utils")
                return False
            return True
        except Exception:
            logger.warning("无法检查 avahi-publish-service 可用性")
            return False

    @property
    def available(self) -> bool:
        return self._available

    def start(self):
        """通过 avahi-publish-service 子进程发布 mDNS 服务"""
        if not self._available:
            logger.warning("avahi-publish-service 不可用，跳过 mDNS 广告")
            return False

        if self._running:
            return True

        try:
            # Build TXT record arguments: "key=value" "key=value" ...
            txt_args = []
            for k, v in self._txt_records.items():
                txt_args.append(f"{k}={v}")

            # Build command:
            # avahi-publish-service <name> <type> <port> <txt-record>...
            cmd = [
                "avahi-publish-service",
                self._service_name,
                self.SERVICE_TYPE,
                str(self.SERVICE_PORT),
            ] + txt_args

            logger.info(f"启动 mDNS 广告: {' '.join(cmd)}")

            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            # Give it a moment to start
            time.sleep(0.5)

            if self._proc.poll() is not None:
                logger.error(f"avahi-publish-service 进程立即退出，返回码: {self._proc.returncode}")
                self._proc = None
                return False

            self._running = True
            logger.info(
                f"✅ mDNS 服务已发布: {self._service_name} "
                f"(_rock5a._tcp :{self.SERVICE_PORT})"
            )
            return True

        except FileNotFoundError:
            logger.warning("avahi-publish-service 不可用，mDNS 广告跳过")
            self._available = False
            return False
        except Exception as e:
            logger.error(f"mDNS 广告发布失败: {e}")
            self._available = False
            return False

    def stop(self):
        """终止 avahi-publish-service 子进程，撤销 mDNS 广播"""
        if not self._running:
            return

        if self._proc:
            try:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2)
            except Exception:
                pass

        self._proc = None
        self._running = False
        logger.info("mDNS 服务已停止")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    adv = MDNSAdvertiser()
    if adv.start():
        print("mDNS 广告运行中，按 Ctrl+C 退出")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            adv.stop()
    else:
        print("mDNS 广告启动失败")
