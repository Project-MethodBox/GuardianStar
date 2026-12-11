"""Generate or publish sample messages without a camera or a map API."""

import argparse
import json
import os
from uuid import uuid4

from .common import now_ms
from .integration import BUS_QUEUE, EXCHANGE, INTEGRATION_QUEUE, NAVIGATION_QUEUE, navigation_context, validate_call
from ..voice.intent_router import CallApplication, publish_call

TEST_POSITION = {"lat": 36.2017, "lon": 117.1202, "heading_deg": 92.0, "heading_source": "gnss_course"}


def sample(name, *, at=None):
    stamp = now_ms() if at is None else at
    test_fix = {**TEST_POSITION, "timestamp_ms": stamp}
    cases = {
        "nav-context": lambda: navigation_context(
            {"home_address": "演示小区一号门",
             "home_position": {"lat": 36.202, "lon": 117.121},
             "guides": [{"id": "home", "name": "楼栋指引"}]},
            test_fix, False, 1,
        ),
        "nav-home": lambda: ("NAV_HOME", {}, "带我回家"),
        "nav-destination": lambda: ("NAV_DESTINATION", {"destination": "人民医院"}, "带我去人民医院"),
        "nav-speak": lambda: ("NAV_SPEAK", {"text": "走过前面的红绿灯，在药店门口向左拐。", "expires_ms": stamp + 5000}, ""),
        "bus-query": lambda: ("BUS_QUERY", {"line_name": "302", "station_name": "体育馆站", "direction": "人民医院"}, ""),
        "obstacle": lambda: ("OBSTACLE_ALERT", {
            "risk_level": "HIGH", "category": "motorcycle", "distance_m": 0.95,
            "zone": "CENTER", "command": "STOP", "tts_text": "前面有车，请先停下来。",
            "timestamp_ms": stamp,
        }, ""),
        "visual-degraded": lambda: ("VISUAL_STATUS", {"state": "DEGRADED", "reason": "LOW_LIGHT", "timestamp_ms": stamp}, ""),
    }
    result = cases[name]()
    if name == "nav-context":
        return result
    intent, slots, source = result
    call = {"trace_id": uuid4().hex, "intent": intent, "slots": slots, "raw_text": source}
    validate_call(call)
    return call


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("nav-context", "nav-home", "nav-destination", "nav-speak",
                                         "bus-query", "obstacle", "visual-degraded"))
    parser.add_argument("--publish", action="store_true", help="台架向 RabbitMQ 投递，默认只输出 JSON")
    args = parser.parse_args()
    value = sample(args.case)
    if args.publish:
        if args.case == "nav-context":
            parser.error("nav-context 是 HTTP 响应样例")
        intent = value["intent"]
        target = NAVIGATION_QUEUE if intent in ("NAV_HOME", "NAV_DESTINATION") else (
            BUS_QUEUE if intent == "BUS_QUERY" else INTEGRATION_QUEUE
        )
        url = os.getenv("GUARDIANSTAR_AMQP_URL", "amqp://127.0.0.1:5672/%2F")
        publish_call(url, EXCHANGE, target, CallApplication(**value))
    print(json.dumps(value, ensure_ascii=False))


if __name__ == "__main__":
    main()
