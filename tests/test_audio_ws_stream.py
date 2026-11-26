#!/usr/bin/env python3
"""Tests for src/audio_ws_stream.py — AudioWSStream class"""

import unittest
import sys
import os
import time
from queue import Queue
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import audio_ws_stream


class TestAudioWSStreamInit(unittest.TestCase):
    """Test constructor and properties"""

    def test_default_initialization(self):
        stream = audio_ws_stream.AudioWSStream()
        self.assertFalse(stream.running)
        self.assertEqual(stream.client_count, 0)
        self.assertIsNotNone(stream.audio_queue)

    def test_custom_queue(self):
        q = Queue(maxsize=50)
        stream = audio_ws_stream.AudioWSStream(audio_capture_queue=q)
        self.assertIs(stream.audio_queue, q)

    def test_port_constant(self):
        self.assertEqual(audio_ws_stream.AudioWSStream.WS_PORT, 8771)

    def test_samples_per_frame_constant(self):
        self.assertEqual(audio_ws_stream.AudioWSStream.SAMPLES_PER_FRAME, 640)


class TestAudioWSStreamStartStop(unittest.TestCase):
    """Test start/stop lifecycle"""

    def test_start_then_stop(self):
        stream = audio_ws_stream.AudioWSStream(host="127.0.0.1", port=0)
        result = stream.start()
        self.assertTrue(result)
        self.assertTrue(stream.running)
        # Give the thread a moment to spin up
        time.sleep(0.1)
        stream.stop()
        # Give the thread a moment to shut down
        time.sleep(0.1)
        self.assertFalse(stream.running)

    def test_double_start(self):
        stream = audio_ws_stream.AudioWSStream(host="127.0.0.1", port=0)
        self.assertTrue(stream.start())
        # Second start should return True (already running)
        self.assertTrue(stream.start())
        stream.stop()
        time.sleep(0.1)


class TestAudioWSStreamQueueBuffering(unittest.TestCase):
    """Test the internal buffering logic (simulated, no WebSocket)"""

    def test_audio_queue_feeds_correctly(self):
        """Verify that audio chunks pushed to the queue can be read back"""
        stream = audio_ws_stream.AudioWSStream()
        audio = np.ones(512, dtype=np.int16) * 1000
        stream.audio_queue.put(audio)
        chunk = stream.audio_queue.get(timeout=0.1)
        self.assertEqual(len(chunk), 512)
        self.assertEqual(chunk.dtype, np.int16)
        self.assertEqual(chunk[0], 1000)

    def test_multiple_chunks_queued(self):
        stream = audio_ws_stream.AudioWSStream()
        for i in range(10):
            chunk = np.full(512, i, dtype=np.int16)
            stream.audio_queue.put(chunk)
        self.assertEqual(stream.audio_queue.qsize(), 10)


class TestAudioWSStreamStatistics(unittest.TestCase):
    """Test statistics counters"""

    def test_initial_stats_zero(self):
        stream = audio_ws_stream.AudioWSStream()
        self.assertEqual(stream._frames_sent, 0)
        self.assertEqual(stream._bytes_sent, 0)


class TestResampleToInt16(unittest.TestCase):
    """抗混叠降采样 (48kHz→16kHz) 的纯函数测试"""

    def test_passthrough_when_rates_equal(self):
        # 同采样率：直接返回，长度不变
        sig = np.arange(480, dtype=np.int16)
        out = audio_ws_stream.resample_to_int16(sig, 16000, 16000)
        self.assertEqual(len(out), 480)
        # 应保留相同内容（仅做 int16 安全转换）
        np.testing.assert_array_equal(out.astype(np.int64), sig.astype(np.int64))

    def test_downsample_ratio_3_to_1_length(self):
        # 48k→16k : 输入 N 个样本, 输出约 N/3
        sig = np.random.RandomState(0).randint(-2000, 2000, 480).astype(np.int16)
        out = audio_ws_stream.resample_to_int16(sig, 48000, 16000)
        # resample_poly 输出长度 = ceil(N * down / up)；这里 up=16000 down=48000? no:
        # we go 48k -> 16k, so output rate / input rate = 1/3 -> len ≈ 160
        self.assertAlmostEqual(len(out), 160, delta=2)

    def test_downsample_attenuates_high_band(self):
        # 输入 30 kHz 纯音 (高于 16kHz Nyquist 8kHz)：
        # 抗混叠滤波器应大幅衰减此分量，输出接近静音。
        sr_in, sr_out = 48000, 16000
        t = np.arange(int(0.05 * sr_in)) / sr_in
        sig = (0.9 * np.sin(2 * np.pi * 30000 * t)).astype(np.float32)
        out = audio_ws_stream.resample_to_int16(sig, sr_in, sr_out)
        # 丢弃边界样本 (resample_poly edge-of-block edge effect)
        core = out[8:-8] if len(out) > 16 else out
        self.assertLess(np.max(np.abs(core)), 1500,
                        f"30kHz 应被衰减，实际峰值 {np.max(np.abs(core))}")

    def test_downsample_preserves_low_band(self):
        # 输入 1 kHz 纯音 (低于 8kHz Nyquist)：
        # 抗混叠后应保留主要能量。
        sr_in, sr_out = 48000, 16000
        t = np.arange(int(0.05 * sr_in)) / sr_in
        sig = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
        out = audio_ws_stream.resample_to_int16(sig, sr_in, sr_out)
        core = out[8:-8] if len(out) > 16 else out
        self.assertGreater(np.max(np.abs(core)), 8000,
                           f"1kHz 应保留，实际峰值 {np.max(np.abs(core))}")

    def test_int16_clipping_no_overflow(self):
        # 满量程 float 1.0 不应产生越界 32768
        sig = np.full(48, 1.0, dtype=np.float32)
        out = audio_ws_stream.resample_to_int16(sig, 48000, 16000)
        self.assertTrue(out.max() <= 32767)
        self.assertTrue(out.min() >= -32768)

    def test_accepts_float32_and_int16(self):
        a = np.full(48, 500, dtype=np.int16).astype(np.float32) / 32768.0
        out_f = audio_ws_stream.resample_to_int16(
            np.full(48, 0.015, dtype=np.float32), 48000, 16000)
        out_i = audio_ws_stream.resample_to_int16(
            np.full(48, 500, dtype=np.int16), 48000, 16000)
        self.assertEqual(out_f.dtype, np.int16)
        self.assertEqual(out_i.dtype, np.int16)


if __name__ == '__main__':
    unittest.main()
