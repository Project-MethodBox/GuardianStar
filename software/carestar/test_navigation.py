import sys
import threading
import unittest
from unittest.mock import Mock, patch

with patch.dict(sys.modules, {"maix_lvgl": Mock()}):
    from software.carestar import main as app


class VoiceNavigationTests(unittest.TestCase):
    def setUp(self):
        ui = self.ui = app.CareStarUI.__new__(app.CareStarUI)
        ui.mode = "result"
        ui._voice_lock = threading.Lock()
        ui._voice_q = []
        ui._nav_trace = None
        ui._bus = app.erd.LocalBus()
        ui._bus.subscribe("NAV_DESTINATION", ui._on_destination)
        ui._navigate_to = Mock()
        ui._speak = Mock()
        ui.txt_reply = ui.txt_prompt = ui.txt_said = Mock()
        self.session = app.VoiceSession(ui._post_voice)

    def dispatch(self, places):
        ui = self.ui
        with (
            patch.object(app.erd, "publish", return_value=False) as log,
            patch.object(app, "amap_search", return_value=places) as search,
            patch.object(app.threading, "Thread") as thread,
        ):
            self.session._find_and_post("", "去中心医院。")
            search.assert_not_called()
            ui._on_voice_poll()
            call = log.call_args.args[0]
            self.assertEqual(call["intent"], "NAV_DESTINATION")
            self.assertEqual(call["slots"], {"destination": "中心医院"})
            worker = thread.call_args.kwargs
            worker["target"](*worker["args"])
            search.assert_called_once_with("中心医院", app.PLACE_COUNT)

    def test_unique_destination(self):
        self.dispatch([{"name": "中心医院", "location": "120,36"}])
        self.ui._on_voice_poll()
        self.ui._navigate_to.assert_called_once_with(0)

    def test_hospital_before_departments(self):
        self.dispatch([{"name": "其他医院", "location": "120,36"},
                       {"name": "青岛中心医院", "location": "120,36"},
                       {"name": "青岛中心医院急诊科", "location": "120,36"}])
        self.ui._on_voice_poll()
        self.ui._navigate_to.assert_called_once_with(0)
        self.assertEqual(self.ui._places_list[0]["name"], "青岛中心医院")

    def test_multiple_sites(self):
        self.dispatch([{"name": "中心医院(东院)", "location": "120,36"}, {"name": "中心医院(西院)", "location": "121,36"}])
        self.ui._on_voice_poll()
        self.assertEqual(len(self.ui._pending_places), 2)
        self.ui._navigate_to.assert_not_called()

    def test_missing_coordinates(self):
        self.dispatch([{"location": ""}])
        self.ui._on_voice_poll()
        self.ui._navigate_to.assert_not_called()
        self.ui._speak.assert_called_once()

    def test_stale_result(self):
        self.dispatch([{"name": "中心医院(东院)", "location": "120,36"}])
        self.ui._nav_trace = None
        self.ui._on_voice_poll()
        self.ui._navigate_to.assert_not_called()

    def test_cancel(self):
        self.session.stop_flag.set()
        self.session._find_and_post("", "去中心医院")
        self.assertEqual(self.ui._voice_q, [])

    def test_walk_step_tts_uses_steps_and_destination(self):
        ui = self.ui
        ui._nav_steps = [{"kind": "walk", "action": "左转", "distance": "56"}]
        ui._step_idx = 0
        ui._spoken_key = None
        ui._arrived = False
        ui.selected_place = {"name": "中心医院"}
        ui._target_bearing = None
        ui._heading = None
        ui._speak_step()
        self.assertEqual(
            ui._speak.call_args.args[0],
            "向左转，约 80 步，前往中心医院",
        )
