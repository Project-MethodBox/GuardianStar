import sys
import unittest
from unittest.mock import Mock, patch

with patch.dict(sys.modules, {"maix_lvgl": Mock()}):
    from software.carestar import main as app


class HeadingTests(unittest.TestCase):
    def setUp(self):
        self.gps = app.GPS()
        self.clock = self.enterContext(patch.object(app._time, "monotonic", return_value=100))
        self.enterContext(patch.object(app, "GPS_DEV", self.gps))
        self.enterContext(patch.object(app, "NAV_DEMO", False))

    def feed(self, second, angle, speed="2", status="A"):
        self.clock.return_value = 100 + second
        body = f"GNRMC,1200{second:02d},{status},3608.000,N,12022.000,E,{speed},{angle},010125,,,A"
        checksum = 0
        for c in body:
            checksum ^= ord(c)
        self.gps._parse(f"${body}*{checksum:02X}")
        return app.bearings.resolve(self.gps)[0]

    def test_north_wrap_and_stop(self):
        self.assertIsNone(self.feed(1, 359))
        self.assertEqual(self.feed(2, 1), 0)
        self.assertIsNone(self.feed(3, 0, "0.1"))
        self.assertIsNone(self.feed(4, 90))
        self.assertEqual(self.feed(5, 90), 90)

    def test_invalid_and_discontinuity(self):
        self.feed(1, 10)
        self.assertIsNone(self.feed(2, 270))
        self.assertEqual(self.feed(3, 270), 270)
        self.assertIsNone(self.feed(4, ""))
        self.assertIsNone(self.feed(5, 90, status="V"))
        self.assertFalse(self.gps.valid)

    def test_duplicates_checksum_and_expiry(self):
        self.feed(1, 12)
        self.assertIsNone(self.feed(1, 12))
        self.gps._parse("$GNRMC,120002,A,3608.000,N,12022.000,E,2,12,010125,,,A*XX")
        self.assertIsNone(self.gps.motion)
        self.assertEqual(self.feed(2, 12), 12)
        self.clock.return_value += 3
        self.gps._parse("$GNGGA,120005,3608.000,N,12022.000,E,1,08")
        self.assertEqual(app.bearings.resolve(self.gps), (None, "方向未知"))
        self.gps.updated -= 4
        self.assertEqual(app.bearings.resolve(self.gps), (None, "等待定位"))

    def test_ui_and_voice(self):
        ui = app.CareStarUI.__new__(app.CareStarUI)
        ui._nav_page = Mock()
        ui._obstacle_until = ui._step_idx = 0
        ui._nav_steps = [{"kind": "walk", "action": "左转"}]
        ui._transit_page = ui._spoken_key = None
        ui._nav_ticks, ui._nav_labels = [Mock()], [Mock()]
        ui._nav_target_line, ui._nav_center_tick, ui._nav_icon_canvas = Mock(), Mock(), Mock()
        ui._nav_dir_text, ui._nav_dist_text = Mock(), Mock()
        ui._speak, ui._set_nav_icon = Mock(), Mock()
        ui._arrived, ui._nav_distance, ui._step_action = False, 120, ""
        ui._target_bearing = 90
        ui._update_nav_ui()
        ui._nav_dir_text.set_text.assert_called_with("等待定位")
        ui._speak_step()
        ui._speak.assert_not_called()
        self.feed(1, 0)
        self.feed(2, 0)
        ui._update_nav_ui()
        ui._speak_step()
        ui._set_nav_icon.assert_called_with("right")
        self.assertTrue(ui._speak.call_args.args[0].startswith("向右转"))
        self.feed(3, 0, "0")
        ui._update_nav_ui()
        ui._nav_dir_text.set_text.assert_called_with("方向未知")
        ui._nav_icon_canvas.add_flag.assert_called()

    def test_demo_only_origin_and_offset(self):
        ui = app.CareStarUI.__new__(app.CareStarUI)
        ui.mode, ui._heading = "nav", None
        ui.selected_place = {"location": "121,37"}
        ui._speak_step = Mock()
        plan = self.enterContext(patch.object(app, "amap_transit_plan",
                                              return_value=(50, [{"kind": "walk", "azimuth": 10}])))
        self.feed(1, 75)
        ui._plan_nav(ui.selected_place)
        self.assertEqual(plan.call_args.args[:2], (self.gps.lon, self.gps.lat))
        self.assertIsNone(ui._heading)
        with patch.object(app, "NAV_DEMO", True):
            ui._plan_nav(ui.selected_place)
        self.assertEqual(plan.call_args.args[:2], app.QINGDAO_TEXTILE_VALLEY[::-1])
        self.assertEqual(ui._heading, 330)

    def test_stop_rotate_and_reacquire(self):
        fusion = self.gps.fusion
        self.feed(1, 350)
        fusion.sample([0, 1, 0, 0, 0, 0], 101.98)
        self.assertEqual(self.feed(2, 350), 350)
        for i in range(51):
            fusion.sample([0, 1, 0, 0, -90, 0], 102 + i/50)
        self.assertAlmostEqual(self.feed(3, 0, "0"), 80)
        for i in range(1, 101):
            fusion.sample([0, 1, 0, 0, 0, 0], 103 + i/50)
            if i == 50:
                self.feed(4, 90)
        self.assertAlmostEqual(self.feed(5, 90), 83.5)
        self.gps.updated -= 4
        self.assertEqual(app.bearings.resolve(self.gps), (None, "等待定位"))


class FusionTests(unittest.TestCase):
    def test_no_absolute_heading_before_motion(self):
        fusion = app.bearings.Fusion()
        fusion.sample([0, 0, 1, 0, 0, 50], 1)
        self.assertIsNone(fusion.read(1))

    def test_tilted_device_wrap_and_correction(self):
        fusion = app.bearings.Fusion()
        for i in range(51):
            fusion.sample([0.6, 0, 0.8, 12, 0, 16], i/50)
            if i == 0:
                fusion.correct(10, 0)
        self.assertAlmostEqual(fusion.read(1), 350)
        fusion.correct(10, 1)
        self.assertAlmostEqual(fusion.read(1), 357)

    def test_stale_or_interrupted_imu(self):
        fusion = app.bearings.Fusion()
        still = [0, 0, 1, 0, 0, 0.4]
        fusion.sample(still, 0)
        fusion.correct(15, 0)
        fusion.sample([0, 0, 1, 0, 0, float("nan")], 0.1)
        self.assertIsNone(fusion.read(0.3))
        fusion.sample(still, 1)
        self.assertIsNone(fusion.read(1))
        fusion.correct(20, 1)
        for i in range(1, 131):
            fusion.sample(still, 1 + i/10)
        self.assertIsNone(fusion.read(14))

    def test_one_sensor_serves_both_consumers(self):
        stop = Mock()
        stop.is_set.side_effect = [False, False, True, True]
        ext = Mock()
        ext.imu.IMU.return_value.read.return_value = [0, 1, 0, 0, 0, 0]
        alerts, fusion = Mock(), Mock()
        with patch.dict(sys.modules, {"maix": Mock(), "maix.ext_dev": ext}):
            app.bearings.run_imu(stop, fusion, alerts)
        ext.imu.IMU.assert_called_once()
        ext.imu.IMU.return_value.read.assert_called_once()
        alerts.sample.assert_called_once()
        self.assertEqual(alerts.sample.call_args, fusion.sample.call_args)
