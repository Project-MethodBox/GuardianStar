"""适老化导航话术转换。

把导航接口返回的方位角、距离和地标信息转换成简短的语音 / 屏幕文案：

- 用「直行、稍向左转、向左转、稍向右转、向右转、请掉头」替代绝对方位；
- 短距离把米换算成步数，长距离保留公里；
- 根据目的地或途经地标生成「前往某地」「前方经过某地」提示。

本模块只做纯文本和数值转换，不调用地图接口、不连接硬件，也不负责安全判断。
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Optional

STRAIGHT_DEG = 15.0
UTURN_DEG = 135.0
TURN_DEG = 45.0
DEFAULT_STEP_LENGTH_M = 0.70

CARDINAL_AZIMUTH = {
    "北": 0.0,
    "东北": 45.0,
    "东": 90.0,
    "东南": 135.0,
    "南": 180.0,
    "西南": 225.0,
    "西": 270.0,
    "西北": 315.0,
}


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
    """返回目标方向相对当前朝向的夹角，范围为 -180 到 180 度。"""
    target = normalize_degrees(target_bearing)
    current = normalize_degrees(heading)
    if target is None or current is None:
        return None
    return ((target - current + 180.0) % 360.0) - 180.0


def direction_for_bearing(target_bearing: Any, heading: Any) -> tuple[Optional[str], str]:
    """根据目标方位角和当前朝向返回方向键与适老化方向文案。"""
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


def orientation_to_bearing(orientation: Any) -> Optional[float]:
    """把中文方位或方位角转换成标准方位角。"""
    if isinstance(orientation, (int, float)):
        return normalize_degrees(orientation)
    return CARDINAL_AZIMUTH.get(str(orientation or "").strip())


def direction_for_orientation(orientation: Any, heading: Any) -> tuple[Optional[str], str]:
    """把「东 / 南 / 西 / 北」等绝对方位转换为相对当前朝向的左右方向。"""
    bearing = orientation_to_bearing(orientation)
    return direction_for_bearing(bearing, heading)


def direction_for_action(action: Any) -> tuple[str, str]:
    """没有方位角时，从路线动作文案回退到方向判断。"""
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
    """把距离转换成老人更容易理解的步行距离文案。"""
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


def _place_name(place: Any) -> str:
    if not isinstance(place, Mapping):
        return ""
    for key in ("name", "address", "destination"):
        value = str(place.get(key) or "").strip()
        if value:
            return value
    return ""


def landmark_prompt(destination: Any = None, guides: Any = None) -> tuple[str, str]:
    """生成目的地或途经地标提示。

    返回值为 ``(提示文案, 地标类型)``；类型为 ``destination``、``guide`` 或空串。
    """
    name = _place_name(destination)
    if name:
        return f"前往{name}", "destination"
    if isinstance(guides, Sequence):
        for guide in guides:
            name = _place_name(guide)
            if name:
                return f"前方经过{name}", "guide"
    return "", ""


def format_route_message(
    *,
    target_bearing: Any = None,
    heading: Any = None,
    distance_m: Any = None,
    destination: Any = None,
    guides: Any = None,
    action: Any = None,
) -> dict[str, Any]:
    """组合单条路线指引的语音文案、屏幕文案和结构化字段。"""
    direction_key, direction_text = direction_for_bearing(target_bearing, heading)
    if not direction_text:
        direction_key, direction_text = direction_for_action(action)

    distance_text = format_distance_meters(distance_m)
    landmark_text, landmark_kind = landmark_prompt(destination, guides)
    parts: list[str] = []
    if direction_text:
        parts.append(direction_text)
    if distance_text:
        parts.append(distance_text)
    if landmark_text:
        parts.append(landmark_text)

    return {
        "direction_key": direction_key,
        "direction_text": direction_text,
        "distance_text": distance_text,
        "landmark_text": landmark_text,
        "landmark_kind": landmark_kind,
        "steps": step_count(distance_m),
        "spoken_text": "，".join(parts),
        "screen_text": "，".join(parts[:2]),
    }


def format_context_summary(context: Mapping[str, Any], heading: Any = None) -> dict[str, Any]:
    """从导航上下文接口响应生成适老化摘要。"""
    if not isinstance(context, Mapping):
        raise ValueError("navigation context 需要 JSON 对象")

    destinations = context.get("destinations") or []
    destination = destinations[0] if isinstance(destinations, Sequence) and destinations else None
    guides = context.get("guides")
    position = context.get("position") if isinstance(context.get("position"), Mapping) else {}
    if heading is None:
        heading = position.get("heading_deg")

    return format_route_message(destination=destination, guides=guides, heading=heading)
