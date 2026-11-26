#!/usr/bin/env python3
"""
模拟 Rock5A 硬件客户端 (仅用于软件层集成测试)
职责：
1. 连接 ws://127.0.0.1:8770 (clientId=rock5a-mock-device, clientRole=rock5a-gesture-device)
2. 模拟发送手势帧序列：
   - 阶段 1：指针移动靠近薛峰水库 (x=0.15, y=0.15)
   - 阶段 2：稳定停留触发吸附 (targetStableMs=200ms)
   - 阶段 3：握拳并保持 (fistLockHoldMs=350ms) 触发锁定 selectedTarget = xuefeng
3. 模拟发送语音文本："预测一下这个水库未来的流量"
"""

import asyncio
import json
import logging
import time
import websockets

logger = logging.getLogger("MockRock5A")
logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [MockRock5A] %(message)s")


class MockRock5aClient:
    def __init__(self, ws_url="ws://127.0.0.1:8770", client_id="rock5a-mock-device"):
        self.ws_url = f"{ws_url}?clientId={client_id}&clientRole=rock5a-gesture-device&origin=http://127.0.0.1"
        self.client_id = client_id
        self.ws = None
        self.seq = 0

    async def connect(self):
        logger.info(f"Connecting to Assistant Runtime: {self.ws_url}")
        self.ws = await websockets.connect(self.ws_url)
        logger.info("✅ Rock5A 模拟客户端已建立 WebSocket 连接")
        # 读取 welcome message
        welcome = await self.ws.recv()
        logger.info(f"Received Welcome: {welcome}")

    async def send_gesture_frame(self, gesture_name="point", x=0.15, y=0.15, confidence=0.95):
        self.seq += 1
        msg = {
            "type": "data",
            "topic": "device/rock5a/gesture",
            "seq": self.seq,
            "device_id": self.client_id,
            "timestamp": time.time(),
            "payload": {
                "gesture_name": gesture_name,
                "x": x,
                "y": y,
                "confidence": confidence,
                "control_enabled": True,
                "coordinate_space": "screen",
                "timestamp": int(time.time() * 1000),
                "primary_hand": "right",
                "hands": {
                    "right": {
                        "gesture": gesture_name,
                        "x": x,
                        "y": y,
                        "confidence": confidence,
                        "is_active": True
                    }
                }
            }
        }
        await self.ws.send(json.dumps(msg, ensure_ascii=False))

    async def emit_voice_query(self, utterance="预测一下这个水库未来的流量"):
        self.seq += 1
        msg = {
            "version": "1.0.0",
            "type": "speech.transcript",
            "requestId": f"req-voice-{int(time.time()*1000)}",
            "correlationId": "",
            "conversationId": "conv-mock-golden-01",
            "idempotencyKey": f"idem-voice-{int(time.time()*1000)}",
            "sessionId": "mock-sess-01",
            "clientId": self.client_id,
            "seq": self.seq,
            "timestamp": int(time.time() * 1000),
            "payload": {
                "text": utterance,
                "isFinal": True,
                "confidence": 0.98,
                "language": "zh-CN"
            }
        }
        await self.ws.send(json.dumps(msg, ensure_ascii=False))
        logger.info(f"🎤 模拟发送语音转写: '{utterance}'")

    async def run_golden_gesture_sequence(self):
        """执行吸附与握拳锁定手势序列"""
        logger.info("▶ 开始发送手势帧序列：靠近薛峰水库...")
        # 1. 移动靠近目标 (100ms)
        for i in range(5):
            await self.send_gesture_frame(gesture_name="point", x=0.15, y=0.15)
            await asyncio.sleep(0.03)

        # 2. 稳定停留触发吸附 (200ms)
        logger.info("▶ 稳定停留 (targetStableMs=200ms)，触发水库吸附与预览...")
        for i in range(8):
            await self.send_gesture_frame(gesture_name="point", x=0.15, y=0.15)
            await asyncio.sleep(0.03)

        # 3. 握拳锁定 (fistLockHoldMs=350ms)
        logger.info("▶ 握拳并保持 (fistLockHoldMs=350ms)，触发薛峰水库锁定...")
        for i in range(15):
            await self.send_gesture_frame(gesture_name="fist", x=0.15, y=0.15)
            await asyncio.sleep(0.03)

        logger.info("✅ 手势序列完成：已锁定目标水库 (xuefeng)")

    async def close(self):
        if self.ws:
            await self.ws.close()
            logger.info("Rock5A 模拟客户端已断开")


if __name__ == "__main__":
    async def main():
        client = MockRock5aClient()
        await client.connect()
        await client.run_golden_gesture_sequence()
        await asyncio.sleep(0.2)
        await client.emit_voice_query("预测一下这个水库未来的流量")
        await asyncio.sleep(1)
        await client.close()

    asyncio.run(main())
