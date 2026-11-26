#!/usr/bin/env python3
"""Tests for src/audio_capture.py — AudioCapture enable_udp switch"""

import unittest
import sys
import os
import socket
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

import audio_capture


class TestAudioCaptureEnableUDP(unittest.TestCase):
    def test_udp_disabled_by_default(self):
        c = audio_capture.AudioCapture()
        self.assertFalse(c.enable_udp)
        self.assertIsNone(c.sock, "no socket should be created when UDP disabled")

    def test_udp_enabled_creates_socket(self):
        c = audio_capture.AudioCapture(enable_udp=True)
        self.assertTrue(c.enable_udp)
        self.assertIsInstance(c.sock, socket.socket)

    def test_send_packet_noop_when_udp_disabled(self):
        c = audio_capture.AudioCapture()
        # 不应该计包、不应抛异常
        audio = np.zeros(512, dtype=np.int16)
        before = c.packets_sent
        c._send_audio_packet(audio)
        self.assertEqual(c.packets_sent, before)

    def test_constructor_accepts_legacy_kwargs(self):
        # 老调用方式仍兼容
        c = audio_capture.AudioCapture(pc_ip="192.168.0.5", pc_port=9999)
        self.assertEqual(c.pc_ip, "192.168.0.5")
        self.assertEqual(c.pc_port, 9999)


if __name__ == '__main__':
    unittest.main()