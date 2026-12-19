import unittest

from hardware.guardian.elderly_navigation import (
    direction_for_action,
    direction_for_bearing,
    direction_for_orientation,
    format_context_summary,
    format_distance_meters,
    format_route_message,
    landmark_prompt,
    step_count,
)


class ElderlyNavigationTests(unittest.TestCase):
    def test_direction_uses_current_heading_not_cardinal_direction(self):
        self.assertEqual(direction_for_bearing(90, 0), ("right", "向右转"))
        self.assertEqual(direction_for_bearing(270, 0), ("left", "向左转"))
        self.assertEqual(direction_for_bearing(180, 0), ("uturn", "请掉头"))
        self.assertEqual(direction_for_bearing(10, 0), ("straight", "直行"))
        self.assertEqual(direction_for_bearing(30, 0), ("right", "稍向右转"))

    def test_cardinal_direction_becomes_relative_to_heading(self):
        self.assertEqual(direction_for_orientation("东", 0), ("right", "向右转"))
        self.assertEqual(direction_for_orientation("北", 90), ("left", "向左转"))
        self.assertEqual(direction_for_orientation("南", 0), ("uturn", "请掉头"))

    def test_action_fallback_when_bearing_is_missing(self):
        self.assertEqual(direction_for_action("左转"), ("left", "向左转"))
        self.assertEqual(direction_for_action("右转"), ("right", "向右转"))
        self.assertEqual(direction_for_action("掉头"), ("uturn", "请掉头"))
        self.assertEqual(direction_for_action(""), ("straight", "直行"))

    def test_distance_uses_steps_for_short_walks_and_keeps_kilometers(self):
        self.assertEqual(format_distance_meters(5), "几步路")
        self.assertEqual(step_count(35), 50)
        self.assertEqual(format_distance_meters(35), "约 50 步")
        self.assertEqual(format_distance_meters(250), "约 360 步")
        self.assertEqual(format_distance_meters(1200), "约 1.2 公里")
        self.assertEqual(format_distance_meters(None), "")

    def test_landmark_prompt_prefers_destination_then_guide(self):
        self.assertEqual(landmark_prompt({"name": "中心医院"}), ("前往中心医院", "destination"))
        self.assertEqual(
            landmark_prompt(guides=[{"name": "菜市场"}, {"name": "公园"}]),
            ("前方经过菜市场", "guide"),
        )
        self.assertEqual(landmark_prompt(), ("", ""))

    def test_route_message_combines_direction_distance_and_landmark(self):
        message = format_route_message(
            target_bearing=90,
            heading=0,
            distance_m=35,
            destination={"name": "中心医院"},
        )
        self.assertEqual(message["direction_key"], "right")
        self.assertEqual(message["distance_text"], "约 50 步")
        self.assertEqual(message["landmark_text"], "前往中心医院")
        self.assertEqual(message["spoken_text"], "向右转，约 50 步，前往中心医院")
        self.assertEqual(message["screen_text"], "向右转，约 50 步")
        self.assertEqual(message["steps"], 50)

    def test_context_summary_reads_destination_and_guides(self):
        context = {
            "position": {"heading_deg": 0},
            "destinations": [{"name": "人民医院", "address": "长江路 12 号"}],
            "guides": [{"id": "market", "name": "菜市场"}],
        }
        summary = format_context_summary(context)
        self.assertEqual(summary["landmark_text"], "前往人民医院")
        self.assertIn("人民医院", summary["spoken_text"])

    def test_context_summary_falls_back_to_guide_when_no_destination(self):
        summary = format_context_summary({"guides": [{"name": "楼栋指引"}]})
        self.assertEqual(summary["landmark_text"], "前方经过楼栋指引")


if __name__ == "__main__":
    unittest.main()
