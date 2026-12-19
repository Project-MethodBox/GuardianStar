import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from hardware.guardian.common import request
from hardware.guardian.integration import EXCHANGE, validate_call
from hardware.guardian.integration_demo import sample
from hardware.guardian.runtime import HERE, VOICE_CONFIG, EdgeServer, Runtime, read
from hardware.guardian.uart_bridge import decode, encode, process


class HandoffIntegration(unittest.TestCase):
    def setUp(self):
        self.scratch = TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        config = read(HERE / "settings.toml")
        config["edge"].update(state_dir=self.scratch.name, listen_port=0)
        self.speaker = Mock()
        self.runtime = Runtime(config, {"cam_token": "device-test-only"}, read(VOICE_CONFIG / "settings.toml"), {}, speaker=self.speaker)
        self.addCleanup(self.runtime.close)

    def test_navigation_context_follows_position_profile_and_privacy(self):
        self.runtime.store.set("profile", {
            "home_address": "演示小区",
            "contacts": [{"name": "private"}],
            "guides": [{"id": "home", "name": "楼栋指引", "audio_base64": "private"}],
        })
        self.runtime.store.set("profile_version", 7)
        with EdgeServer(self.runtime) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                endpoint = f"http://127.0.0.1:{server.server_port}"
                with self.assertRaises(HTTPError) as failure:
                    urlopen(endpoint + "/v1/navigation/context")
                self.assertEqual(failure.exception.code, 401)
                get = lambda: request(endpoint + "/v1/navigation/context", token="device-test-only")
                self.assertIsNone(get()["position"])
                request(endpoint + "/v1/sensor", {"sensor_type": "POSITION",
                        "position": {"lat": 36.21, "lon": 117.12, "heading_deg": 80}}, token="device-test-only")
                now = get()
                self.assertEqual(now["position"]["heading_source"], "gnss_course")
                self.assertEqual(now["home"]["address"], "演示小区")
                self.assertEqual(now["guides"], [{"id": "home", "name": "楼栋指引"}])
                self.assertEqual(now["elderly"]["landmark_text"], "前方经过楼栋指引")
                self.assertEqual(now["profile_version"], 7)
                self.assertNotIn("contacts", now)
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_navigation_bus_writeback_and_queue_reply(self):
        with patch.object(self.runtime.bus, "reply") as reply, patch.object(self.runtime.transit, "query",
                                                                            return_value={"status": "ok", "text": "已到站"}):
            call = sample("bus-query")
            call["slots"]["reply_queue"] = "guardianstar.reply.navigation.fixture"
            self.runtime.handle_call(call)
            self.runtime.handle_call(call)
            reply.assert_called_once_with(call["slots"]["reply_queue"],
                                          {"trace_id": call["trace_id"], "intent": "BUS_INFORMATION",
                                           "status": "ok", "text": "已到站"})
        nav = sample("nav-speak")
        self.runtime.handle_call(nav)
        self.speaker.say.assert_called_once_with(nav["slots"]["text"], expires_ms=nav["slots"]["expires_ms"])
        self.assertEqual(EXCHANGE, "guardianstar.intents")

    def test_uart_obstacle_idempotency_and_staleness(self):
        from hardware.guardian.common import now_ms
        current = now_ms()
        def send(call):
            return decode(process(encode({"v": 1, "id": call["trace_id"], "type": "call", "payload": call}),
                                  self.runtime.handle_call, self.runtime.receive_sensor))
        alert = sample("obstacle", at=current - 50)
        self.assertTrue(send(alert)["ok"])
        self.assertTrue(send(alert)["ok"])
        near = sample("obstacle", at=current - 10)
        self.assertTrue(send(near)["ok"])
        self.assertTrue(send(sample("obstacle", at=current - 700))["ok"])
        invalid = sample("obstacle")
        invalid["slots"]["distance_m"] = 0
        self.assertFalse(send(invalid)["ok"])
        self.speaker.say.assert_called_once()
        self.assertEqual(self.runtime.store.pending()[0]["event_id"], alert["trace_id"])
        visual = sample("visual-degraded", at=current)
        self.assertTrue(send(visual)["ok"])
        self.assertEqual(self.runtime.store.get("visual_status")["state"], "DEGRADED")

    def test_integration_samples_and_unknown_distance(self):
        for fixture in ("nav-home", "nav-destination", "nav-speak", "bus-query", "obstacle", "visual-degraded"):
            self.assertEqual(validate_call(sample(fixture))[0], sample(fixture)["intent"])
        unknown = sample("obstacle")
        unknown["slots"]["distance_m"] = -1
        validate_call(unknown)
        with self.assertRaises(ValueError):
            decode(b'{"v":1,"id":"1"}')


if __name__ == "__main__":
    unittest.main()
