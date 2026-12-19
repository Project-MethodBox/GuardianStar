"""CareStar 板端导航的适老化话术转换。

只做纯数值和文案转换：把步行距离换算成步数、把路线动作转成左右方向，
并补充目的地地标提示。模块不调用地图接口、不访问硬件。
"""
from __future__ import annotations

import math
from typing import Any, Optional

STRAIGHT_DEG = 15.0
UTURN_DEG = 135.0
TURN_DEG = 45.0
DEFAULT_STEP_LENGTH_M = 0.70


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalize_degrees(value: Any) -> Optional[float]:
    number = _number(value)
    if number is None:
        return None
    return number % 360.0


def relative_bearing(target_bearing: Any, heading: Any) -> Optional[float]:
    target = normalize_degrees(target_bearing)
    current = normalize_degrees(heading)
    if target is None or current is None:
        return None
    return ((target - current + 180.0) % 360.0) - 180.0


def direction_for_bearing(target_bearing: Any, heading: Any) -> tuple[Optional[str], str]:
    delta = relative_bearing(target_bearing, heading)
    if delta is None:
        return None, ""
    if abs(delta) <= STRAIGHT_DEG:
        return "straight", "直行"
    if abs(delta) > UTURN_DEG:
        return "uturn", "请掉头"
    if delta > 0:
        return "right", "向右转" if delta > TURN_DEG else "稍向右转"
    return "left", "向左转" if delta < -TURN_DEG else "稍向左转"


def direction_for_action(action: Any) -> tuple[str, str]:
    text = str(action or "")
    if "左" in text:
        return "left", "向左转"
    if "右" in text:
        return "right", "向右转"
    if "掉头" in text or "调头" in text:
        return "uturn", "请掉头"
    return "straight", "直行"


def step_count(meters: Any, step_length_m: float = DEFAULT_STEP_LENGTH_M) -> Optional[int]:
    meters_value = _number(meters)
    if meters_value is None or meters_value <= 0:
        return None
    return max(1, round(meters_value / step_length_m))


def format_distance_meters(meters: Any, step_length_m: float = DEFAULT_STEP_LENGTH_M) -> str:
    meters_value = _number(meters)
    if meters_value is None:
        return ""
    if meters_value <= 0:
        return "就在眼前"
    if meters_value < 10:
        return "几步路"
    if meters_value >= 1000:
        return f"约 {meters_value / 1000.0:.1f} 公里"

    raw_steps = step_count(meters_value, step_length_m) or 1
    if meters_value < 100:
        steps = max(1, round(raw_steps / 5.0) * 5)
    else:
        steps = max(10, round(raw_steps / 10.0) * 10)
    return f"约 {steps} 步"


def place_name(place: Any) -> str:
    if not isinstance(place, dict):
        return ""
    for key in ("name", "address", "destination"):
        value = str(place.get(key) or "").strip()
        if value:
            return value
    return ""


def destination_prompt(place: Any) -> str:
    name = place_name(place)
    return f"前往{name}" if name else ""


def format_walk_message(
    *,
    target_bearing: Any = None,
    heading: Any = None,
    action: Any = None,
    distance_m: Any = None,
    destination: Any = None,
    include_destination: bool = False,
) -> dict[str, Any]:
    direction_key, direction_text = direction_for_bearing(target_bearing, heading)
    if not direction_text:
        direction_key, direction_text = direction_for_action(action)

    distance_text = format_distance_meters(distance_m)
    landmark_text = destination_prompt(destination) if include_destination else ""
    parts = [part for part in (direction_text, distance_text, landmark_text) if part]

    return {
        "direction_key": direction_key,
        "direction_text": direction_text,
        "distance_text": distance_text,
        "landmark_text": landmark_text,
        "steps": step_count(distance_m),
        "spoken_text": "，".join(parts),
        "screen_text": "，".join(parts[:2]),
    }
