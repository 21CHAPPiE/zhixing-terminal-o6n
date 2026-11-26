#!/usr/bin/env python3
"""Tests for src/mdns_advertiser.py — MDNSAdvertiser class"""

import unittest
import sys
import os
from unittest.mock import patch

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

# Force DBUS_AVAILABLE to False for testing (no Avahi daemon in test env)
import importlib

# Patch before import
_original_dbus = None
try:
    import dbus as _dbus
    _original_dbus = _dbus
except ImportError:
    pass

# Simulate no-dbus environment for predictable testing
import types
dbus_mock = types.ModuleType('dbus')
sys.modules['dbus'] = dbus_mock

# Import the module under test
import mdns_advertiser


class TestMDNSAdvertiserInit(unittest.TestCase):
    """Test __init__ behavior"""

    @patch.object(mdns_advertiser.MDNSAdvertiser, '_check_avahi_available', return_value=True)
    def test_default_initialization(self, _mock_check):
        adv = mdns_advertiser.MDNSAdvertiser()
        self.assertTrue(adv.available, "Should be available with mocked Avahi command")
        self.assertFalse(adv._running, "Should not be running initially")

    def test_custom_service_name(self):
        adv = mdns_advertiser.MDNSAdvertiser(service_name="MyService")
        self.assertEqual(adv._service_name, "MyService")

    def test_txt_records_match_spec(self):
        adv = mdns_advertiser.MDNSAdvertiser()
        self.assertEqual(adv.TXT_RECORDS['name'], 'Rock5A')
        self.assertEqual(adv.TXT_RECORDS['gesture_ws_port'], '8770')
        self.assertEqual(adv.TXT_RECORDS['audio_ws_port'], '8771')
        self.assertEqual(adv.TXT_RECORDS['protocol_version'], '2.0')
        self.assertIn('gesture', adv.TXT_RECORDS['capabilities'])

    def test_service_constants(self):
        self.assertEqual(mdns_advertiser.MDNSAdvertiser.SERVICE_TYPE, '_rock5a._tcp')
        self.assertEqual(mdns_advertiser.MDNSAdvertiser.SERVICE_PORT, 8770)


class TestMDNSAdvertiserStartStopNoDbus(unittest.TestCase):
    """Test start/stop when dbus is unavailable"""

    def test_start_returns_false_when_unavailable(self):
        adv = mdns_advertiser.MDNSAdvertiser()
        # Force "no avahi" regardless of host platform so the test is
        # reproducible on the rock5a (where avahi IS installed).
        adv._available = False
        result = adv.start()
        self.assertFalse(result, "start() should return False when dbus unavailable")

    def test_stop_is_safe_when_not_running(self):
        adv = mdns_advertiser.MDNSAdvertiser()
        # Should not raise
        try:
            adv.stop()
        except Exception as e:
            self.fail(f"stop() raised {e} unexpectedly")

    def test_start_sets_running_false_on_failure(self):
        adv = mdns_advertiser.MDNSAdvertiser()
        adv._available = False  # see note in test_start_returns_false_when_unavailable
        adv.start()
        self.assertFalse(adv._running)


class TestMDNSAdvertiserTXTEncoding(unittest.TestCase):
    """Test TXT record encoding logic"""

    def test_txt_records_are_strings(self):
        adv = mdns_advertiser.MDNSAdvertiser()
        for k, v in adv.TXT_RECORDS.items():
            self.assertIsInstance(k, str)
            self.assertIsInstance(v, str)

    def test_txt_encoding_produces_valid_format(self):
        """Verify we can encode TXT records into 'key=value' byte strings"""
        adv = mdns_advertiser.MDNSAdvertiser()
        for k, v in adv.TXT_RECORDS.items():
            entry = f"{k}={v}".encode("utf-8")
            self.assertIn(b'=', entry)
            self.assertTrue(entry.startswith(k.encode()))
            self.assertTrue(entry.endswith(v.encode()))


if __name__ == '__main__':
    unittest.main()
