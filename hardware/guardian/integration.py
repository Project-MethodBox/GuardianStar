"""Wire contract for the navigation and obstacle teams."""

import math
import re

from .common import coordinates, now_ms

EXCHANGE = "guardianstar.intents"
NAVIGATION_QUEUE = "guardianstar.app.navigation"
BUS_QUEUE = "guardianstar.app.bus"
NAVIGATION_REPLY_PREFIX = "guardianstar.reply.navigation."
INTEGRATION_QUEUE = "guardianstar.app.device-integration"
INTEGRATION_KEYS = (
    "OBSTACLE_ALERT", "VISUAL_STATUS", "NAV_SPEAK", "NAV_PLAY_GUIDE",
    "NAV_MILESTONE", "POSSIBLE_LOST", "TTS_BROADCAST", "BUS_TRIP_START", "BUS_TRIP_BOARDED",
)
OBSTACLE_MAX_AGE_MS = 500

OBSTACLE_LEVELS = {"HIGH", "CRITICAL"}
ZONES = {"LEFT", "CENTER", "RIGHT"}
COMMANDS = {"STOP", "SLOW_DOWN", "AVOID_LEFT", "AVOID_RIGHT"}
VISUAL_STATES = {"NORMAL", "DEGRADED", "OFFLINE"}


def text(value, label, maximum=240):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label} 需要非空字符串，最长 {maximum} 字符")
    return value.strip()


def timestamp(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} 需要 Unix epoch 毫秒")
    return value


def validate_call(call):
    if not isinstance(call, dict):
        raise ValueError("Call_Application 需要 JSON 对象")
    text(call.get("trace_id"), "trace_id", 100)
    intent = text(call.get("intent"), "intent", 64)
    if not isinstance(call.get("raw_text"), str):
        raise ValueError("raw_text 需要字符串，无来源文本时用空串")
    slots = call.get("slots")
    if not isinstance(slots, dict):
        raise ValueError("slots 需要 JSON 对象")

    if intent == "NAV_DESTINATION":
        text(slots.get("destination"), "destination")
    elif intent in ("NAV_SPEAK", "TTS_BROADCAST"):
        if intent == "TTS_BROADCAST" and (type(slots.get("priority", 3)) is not int or slots.get("priority", 3) not in (1, 2, 3)):
            raise ValueError("priority 必须是 1、2 或 3")
        text(slots.get("text"), "text")
        if "expires_ms" in slots:
            timestamp(slots["expires_ms"], "expires_ms")
    elif intent == "NAV_PLAY_GUIDE":
        text(slots.get("guide_id"), "guide_id", 100)
    elif intent == "NAV_MILESTONE":
        text(slots.get("type"), "type", 64)
        if "timestamp_ms" in slots:
            timestamp(slots["timestamp_ms"], "timestamp_ms")
    elif intent == "POSSIBLE_LOST":
        timestamp(slots.get("timestamp_ms"), "timestamp_ms")
        if slots.get("position") is not None:
            coordinates(slots["position"])
    elif intent == "BUS_QUERY":
        text(slots.get("line_name"), "line_name", 100)
        for name in ("station_name", "direction"):
            if name in slots:
                text(slots[name], name, 100)
        if "reply_queue" in slots and (
            not isinstance(slots["reply_queue"], str)
            or not re.fullmatch(r"guardianstar\.reply\.navigation\.[A-Za-z0-9_-]{1,100}", slots["reply_queue"])
        ):
            raise ValueError("reply_queue 需要由导航消费者预先声明")
    elif intent == "BUS_TRIP_START":
        text(slots.get("line_name"), "line_name", 100)
        text(slots.get("direction"), "direction", 100)
        stops = slots.get("stops")
        if not isinstance(stops, list) or not 2 <= len(stops) <= 300:
            raise ValueError("stops 需要按顺序给出 2 至 300 个沿线站点")
        for stop in stops:
            if not isinstance(stop, dict):
                raise ValueError("站点需要 JSON 对象")
            text(stop.get("name"), "stop.name", 100)
            coordinates(stop.get("position"))
    elif intent == "OBSTACLE_ALERT":
        _validate_obstacle(slots)
    elif intent == "VISUAL_STATUS":
        timestamp(slots.get("timestamp_ms"), "timestamp_ms")
        if not isinstance(slots.get("state"), str) or slots["state"] not in VISUAL_STATES:
            raise ValueError("视觉状态不在注册范围")
        if "reason" in slots:
            text(slots["reason"], "reason")
    return intent, slots, call["trace_id"]


def _validate_obstacle(slots):
    timestamp(slots.get("timestamp_ms"), "timestamp_ms")
    text(slots.get("category"), "category", 64)
    text(slots.get("tts_text"), "tts_text", 100)
    for name, allowed in (("risk_level", OBSTACLE_LEVELS), ("zone", ZONES), ("command", COMMANDS)):
        if not isinstance(slots.get(name), str) or slots[name] not in allowed:
            raise ValueError(f"{name} 不在避障接口的枚举范围")
    distance = slots.get("distance_m")
    if type(distance) not in (int, float) or not (distance == -1 or math.isfinite(distance) and distance > 0):
        raise ValueError("distance_m 需要为正数，无法关联有效回波时用 -1")


def navigation_context(profile, fix, busy, version):
    home = {"address": profile.get("home_address", ""), "position": profile.get("home_position")}
    if home["position"] is not None:
        home["position"] = coordinates(home["position"])
    dest = [
        {key: item[key] for key in ("id", "name", "address", "position") if key in item}
        for item in profile.get("destinations", []) if isinstance(item, dict)
    ]
    guides = [
        {key: item[key] for key in ("id", "name", "trigger_position", "radius_m") if key in item}
        for item in profile.get("guides", []) if isinstance(item, dict) and item.get("id")
    ]
    return {"contract_version": "2.1", "server_time_ms": now_ms(), "profile_version": version,
            "position": fix, "home": home, "destinations": dest, "guides": guides, "safety_busy": busy}
