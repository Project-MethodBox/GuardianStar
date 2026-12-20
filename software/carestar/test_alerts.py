from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from . import alerts as alerts_mod
from .alerts import Alerts, fresh_fix

with patch.dict(sys.modules, {"maix_lvgl": Mock()}):
    from . import main as app


class AlertTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.cfg = dict(cloud_url="https://example.org", device_id="test", device_token="x" * 32)
        self.board = Alerts(self.folder, self.cfg, Mock(), lambda: None)

    def test_no_plain_http_for_remote(self):
        self.cfg["cloud_url"] = "http://example.org"
        with self.assertRaises(ValueError):
            Alerts(self.folder, self.cfg, Mock(), lambda: None)

    def test_stale_fix(self):
        gps = SimpleNamespace(valid=True, updated=time.time()-31, lat=36, lon=120)
        self.assertIsNone(fresh_fix(gps))
        gps.updated = time.time()
        gps.valid = False
        self.assertIsNone(fresh_fix(gps))

    def test_partial_acceptance_and_ack(self):
        a, b = [self.board.report("PHYSICAL_SOS", {"held_ms": 2000}) for _ in range(2)]
        with patch.object(alerts_mod, "request", return_value={"accepted":[a], "acknowledged":[]}) as send:
            self.assertEqual(self.board.sync(), 1)
            self.assertEqual(set(send.call_args.args[1]), {"events"})
        self.assertEqual(self.board.store.active_alerts(), {a, b})
        self.assertEqual([e["event_id"] for e in self.board.store.pending()], [b])
        with patch.object(alerts_mod, "request", return_value={"accepted":[b], "acknowledged":[a]}):
            self.board.sync()
        self.assertEqual(self.board.store.active_alerts(), {b})

    def test_voice_beats_search_and_chat(self):
        for chat, text in [(False,"我没事。"), (True,"救命！")]:
            self.board.report("FALL_DETECT", {})
            messages = []
            with patch.object(app, "ALERTS", self.board), patch.object(app, "call_v47") as model:
                app.VoiceSession(messages.append, chat=chat)._find_and_post("", text)
                model.assert_not_called()
            self.assertTrue(messages[0]["private"])
            self.assertEqual(self.board.safety.busy(), chat)
        self.assertEqual(len(self.board.store.pending()), 1)

    def test_demo_does_not_raise_alarm(self):
        self.assertIsNone(self.board.voice("我昨天摔倒了"))
        self.assertFalse(self.board.store.pending())

    def test_profile_family_and_milestone(self):
        profile = {"contacts": [{"id": "c1", "name": "周敏", "aliases": ["女儿"], "phone": "13800000000"}]}
        reply = {"accepted": [], "acknowledged": [], "profile": profile, "profile_version": 1}
        with patch.object(alerts_mod, "request", return_value=reply):
            self.board.sync()
        self.assertEqual(self.board.profile()["contacts"][0]["name"], "周敏")
        answer = self.board.family_request("给女儿发消息说我到了")
        self.assertIn("周敏", answer)
        self.assertIn("我到了", answer)
        self.assertIn("周敏", self.board.family_request("给女儿打个电话"))
        self.assertIsNone(self.board.family_request("给邻居发消息说你好"))
        self.board.milestone("DEPARTURE", "开始导航：公园")
        kinds = [event["kind"] for event in self.board.store.pending()]
        self.assertEqual(kinds.count("contact_message"), 1)
        self.assertEqual(kinds.count("contact_call"), 1)
        self.assertEqual(kinds.count("milestone"), 1)

    def test_track_and_geofence(self):
        profile = {"geofence": {"center": {"lat": 36.0, "lon": 120.0}, "radius_m": 100}}
        with patch.object(alerts_mod, "request", return_value={"accepted": [], "acknowledged": [],
                                                              "profile": profile, "profile_version": 2}):
            self.board.sync()
        now = time.time()
        self.board.gps = lambda: SimpleNamespace(lat=36.0, lon=120.0, valid=True, updated=now)
        self.board.sample_location()
        self.assertEqual([event["kind"] for event in self.board.store.pending()], ["track"])
        self.board.gps = lambda: SimpleNamespace(lat=36.1, lon=120.0, valid=True, updated=now)
        self.board.sample_location()
        pending = self.board.store.pending()
        self.assertIn("alert", [event["kind"] for event in pending])
        alert = next(event for event in pending if event["kind"] == "alert")
        self.assertEqual(alert["data"]["sensor_type"], "GEOFENCE_EXIT")

    def test_sos_gpio_long_press(self):
        state = {"value": 1}
        class FakeGPIO:
            def __init__(self, pin, mode, pull):
                state["pin"] = pin
                state["pull"] = pull
            def value(self):
                return state["value"]
        class FakePinmap:
            @staticmethod
            def get_pin_functions(pin):
                return ["GPIOB2", "PWM4"] if pin == "B2" else []
            @staticmethod
            def set_pin_function(pin, func):
                state["func"] = (pin, func)
        fake_gpio = SimpleNamespace(GPIO=FakeGPIO, Mode=SimpleNamespace(IN=1),
                                    Pull=SimpleNamespace(PULL_UP=2, PULL_DOWN=3))
        fake = SimpleNamespace(gpio=fake_gpio, pinmap=FakePinmap)
        captured = []
        self.board.safety = SimpleNamespace(event=captured.append, location=lambda: None, tick=lambda: None)
        self.board.sos_hold = 0.05
        with patch.dict(sys.modules, {"maix": fake, "maix.gpio": fake_gpio, "maix.pinmap": FakePinmap}):
            worker = threading.Thread(target=self.board._monitor, daemon=True)
            worker.start()
            try:
                time.sleep(0.15)
                self.assertEqual(state["func"], ("B2", "GPIOB2"))
                self.assertEqual(state["pin"], "GPIOB2")
                self.assertEqual(state["pull"], 2)
                self.assertFalse(captured)
                state["value"] = 0
                deadline = time.time() + 1.5
                while time.time() < deadline and not captured:
                    time.sleep(0.02)
            finally:
                self.board.close()
                worker.join(timeout=1)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["sensor_type"], "PHYSICAL_SOS")
        self.assertGreaterEqual(captured[0]["metrics"]["held_ms"], 50)

    def test_pairing_code(self):
        code = "a1" * 24
        with patch.object(alerts_mod, "request", return_value={"code": code, "expires_at": 0}) as call:
            self.assertEqual(self.board.pairing_code(), "GS1:" + code)
            self.assertTrue(call.call_args.args[0].endswith("/v1/devices/test/pairing"))
        from . import pairing
        matrix = pairing.qr_matrix("GS1:" + code)
        self.assertEqual((len(matrix), len(matrix[0])), (33, 33))
        self.assertIn("<svg", pairing.qr_svg(matrix))
