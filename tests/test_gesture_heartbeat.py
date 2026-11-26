import unittest
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from gesture_heartbeat import GestureBroadcaster


def _payload(right_gesture, right_active=True, control_enabled=False):
    return {
        'right': {'gesture': right_gesture, 'x': 0.5, 'y': 0.5, 'is_active': right_active},
        'left':  {'gesture': '无', 'x': 0.5, 'y': 0.5, 'is_active': False},
        'control_enabled': control_enabled,
        'timestamp': 0.0,
    }


def _two_hand_payload(left_gesture='张开手掌', right_gesture='张开手掌',
                      combined='none', primary_hand='right'):
    return {
        'right': {'gesture': right_gesture, 'x': 0.6, 'y': 0.5, 'is_active': True},
        'left': {'gesture': left_gesture, 'x': 0.4, 'y': 0.5, 'is_active': True},
        'combined': combined,
        'primary_hand': primary_hand,
        'control_enabled': True,
    }


class TestGestureBroadcaster(unittest.TestCase):

    def test_first_event_emitted(self):
        b = GestureBroadcaster()
        self.assertTrue(b.should_emit(_payload('张开手掌'), now=0.0))

    def test_unchanged_state_blocked_within_window(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        self.assertTrue(b.should_emit(_payload('张开手掌'), now=0.0))
        self.assertFalse(b.should_emit(_payload('张开手掌'), now=0.4))

    def test_unchanged_state_heartbeats_after_window(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.should_emit(_payload('张开手掌'), now=0.0)
        self.assertFalse(b.should_emit(_payload('张开手掌'), now=0.3))
        self.assertTrue(b.should_emit(_payload('张开手掌'), now=0.6))
        self.assertFalse(b.should_emit(_payload('张开手掌'), now=0.7))

    def test_change_gesture_emitted_immediately(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.should_emit(_payload('握拳'), now=0.0)
        self.assertTrue(b.should_emit(_payload('张开手掌'), now=0.1))

    def test_change_control_enabled_emitted_immediately(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.should_emit(_payload('张开手掌', control_enabled=False), now=0.0)
        self.assertTrue(b.should_emit(_payload('张开手掌', control_enabled=True), now=0.05))

    def test_left_hand_change_emitted_immediately(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.should_emit(_two_hand_payload(left_gesture='张开手掌'), now=0.0)
        self.assertTrue(b.should_emit(
            _two_hand_payload(left_gesture='捏合'), now=0.01))

    def test_primary_hand_change_emitted_immediately(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.should_emit(_two_hand_payload(primary_hand='right'), now=0.0)
        self.assertTrue(b.should_emit(
            _two_hand_payload(primary_hand='left'), now=0.01))

    def test_combined_motion_has_bounded_30fps_heartbeat(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        payload = _two_hand_payload(
            left_gesture='捏合', right_gesture='捏合', combined='scale_drag')
        self.assertTrue(b.should_emit(payload, now=0.0))
        self.assertFalse(b.should_emit(payload, now=0.02))
        self.assertTrue(b.should_emit(payload, now=0.031))

    def test_inactive_hand_no_heartbeat(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        self.assertTrue(b.should_emit(_payload('无', right_active=False), now=0.0))
        self.assertFalse(b.should_emit(_payload('无', right_active=False), now=5.0))

    def test_emit_calls_callback_with_full_payload(self):
        sent = []
        def cb(topic, payload):
            sent.append((topic, payload))
        b = GestureBroadcaster(send_fn=cb, heartbeat_s=0.5)
        p = _payload('捏合')
        b.emit('device/rock5a/gesture', p, now=1.0)
        self.assertEqual(len(sent), 1)
        topic, out = sent[0]
        self.assertEqual(topic, 'device/rock5a/gesture')
        self.assertEqual(out['right']['gesture'], '捏合')
        self.assertEqual(out['control_enabled'], False)
        self.assertIn('timestamp', out)

    def test_emit_makes_should_emit_false_within_window(self):
        b = GestureBroadcaster(heartbeat_s=0.5)
        b.emit('t', _payload('握拳'), now=0.0)
        self.assertFalse(b.should_emit(_payload('握拳'), now=0.2))
        self.assertTrue(b.should_emit(_payload('握拳'), now=0.6))


if __name__ == '__main__':
    unittest.main()
