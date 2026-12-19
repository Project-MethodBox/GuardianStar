import unittest

from software.carestar.elderly_navigation import (
    direction_for_action,
    format_distance_meters,
    format_walk_message,
    destination_prompt,
)


class ElderlyNavigationTests(unittest.TestCase):
    def test_short_walk_distance_uses_steps(self):
        self.assertEqual(format_distance_meters(56), "约 80 步")

    def test_long_distance_keeps_kilometers(self):
        self.assertEqual(format_distance_meters(1234), "约 1.2 公里")

    def test_action_fallback_direction(self):
        self.assertEqual(direction_for_action("右转"), ("right", "向右转"))
        self.assertEqual(direction_for_action("掉头"), ("uturn", "请掉头"))

    def test_destination_prompt(self):
        self.assertEqual(destination_prompt({"name": "中心医院"}), "前往中心医院")

    def test_walk_message_adds_landmark_when_requested(self):
        message = format_walk_message(
            action="左转",
            distance_m="56",
            destination={"name": "中心医院"},
            include_destination=True,
        )
        self.assertEqual(
            message["spoken_text"],
            "向左转，约 80 步，前往中心医院",
        )
        self.assertEqual(message["screen_text"], "向左转，约 80 步")


if __name__ == "__main__":
    unittest.main()
