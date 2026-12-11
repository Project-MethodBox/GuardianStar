"""Real-time transit provider adapter and trip reminders."""

from urllib.parse import urlencode

from .common import coordinates, distance_m, request


class Transit:
    def __init__(self, store, speaker, location, endpoint, token="", feed=None):
        self.store = store
        self.speaker = speaker
        self.location = location
        self.endpoint = endpoint
        self.token = token
        self.feed = feed

    def _lookup(self, slots):
        if self.feed:
            return self.feed.lookup(slots, self.location())
        if not self.endpoint:
            return []
        params = {key: slots[key] for key in ("line_name", "station_name", "direction") if slots.get(key)}
        if fix := self.location():
            params.update(lat=fix["lat"], lon=fix["lon"])
        result = request(self.endpoint + ("&" if "?" in self.endpoint else "?") + urlencode(params),
                         token=self.token, timeout=3)
        if not isinstance(result, dict) or not isinstance(result.get("candidates"), list):
            raise ValueError("公交平台响应缺少 candidates")
        return [item for item in result["candidates"] if isinstance(item, dict) and isinstance(item.get("station_name"), str)
                and isinstance(item.get("direction"), str) and self._valid_position(item.get("position"))]

    @staticmethod
    def _valid_position(value):
        try:
            coordinates(value)
            return True
        except ValueError:
            return False

    def query(self, slots):
        try:
            candidates = self._lookup(slots)
            if not slots.get("station_name"):
                fix = self.location()
                if not fix:
                    return {"status": "clarify", "text": "现在还没定位到站台。您在哪一站？"}
                candidates = [
                    item for item in candidates
                    if distance_m(fix, coordinates(item["position"])) <= 100
                ]
            else:
                candidates = [item for item in candidates if item.get("station_name") == slots["station_name"]]
            if slots.get("direction"):
                candidates = [item for item in candidates if item.get("direction") == slots["direction"]]
        except (ValueError, KeyError, TypeError, OSError):
            candidates = []
        if not candidates:
            return {"status": "unavailable", "text": "现在查不到这路车的实时信息。您想改成步行，还是联系家人？"}

        directions = list(dict.fromkeys(item["direction"] for item in candidates if isinstance(item.get("direction"), str)))
        if len(directions) > 1 and not slots.get("direction"):
            return {"status": "clarify", "text": f"您是去哪一个方向，{directions[0]}，还是{directions[1]}？"}
        fix = self.location()
        best = min(candidates, key=lambda item: distance_m(fix, item["position"]) if fix and item.get("position") else 0)
        info = {}
        for name in ("remain_stops", "remain_mins", "next_interval_mins"):
            value = best.get(name)
            info[name] = value if type(value) is int and value >= 0 else None
        if info["remain_stops"] is None and info["remain_mins"] is None:
            return {"status": "unavailable", "text": "现在查不到这路车的实时信息。您想改成步行，还是联系家人？"}

        line = slots["line_name"]
        line = line if line.endswith("路") else line + "路"
        station = best.get("station_name") or slots.get("station_name") or "您所在的站"
        direction = best.get("direction") or "目的地"
        stops, minutes, next_bus = (info[k] for k in ("remain_stops", "remain_mins", "next_interval_mins"))
        if stops is not None and stops <= 1:
            text = f"{line}开往{direction}，快到{station}了。请看清车头牌，再准备上车。"
        elif minutes is not None:
            text = f"{station}的{line}还有{minutes}分钟到。"
            if minutes > 10:
                text += "还要等一会儿，您可以先坐一坐。"
            elif minutes <= 2:
                text += "别着急，慢点走。"
            if stops is not None:
                text += f"车离这里还有{stops}站。"
        else:
            text = f"到{station}的{line}还剩{stops}站。"
        if next_bus is not None:
            text += f"下一班与这班间隔大约{next_bus}分钟。"
        return {"status": "ok", **info, "text": text, "station_name": station, "direction": direction}

    def start_trip(self, slots):
        stops = slots["stops"]
        if len(stops) < 2:
            raise ValueError("公交行程至少要有上车站和下车站")
        for stop in stops:
            coordinates(stop["position"])
            if not stop.get("name"):
                raise ValueError("公交站缺少名称")
        self.store.set("transit_trip", {"line_name": slots["line_name"], "stops": stops, "at": -1,
                                        "phase": "waiting", "direction": slots["direction"]})

    def boarded(self):
        trip = self.store.get("transit_trip")
        if trip and trip["phase"] == "waiting":
            trip.update(phase="riding", at=0)
            self.store.set("transit_trip", trip)

    def update(self, fix):
        trip = self.store.get("transit_trip")
        if not trip or trip["phase"] != "riding":
            return
        nearby = [(distance_m(fix, stop["position"]), index) for index, stop in enumerate(trip["stops"])
                  if index >= trip["at"]]
        distance, index = min(nearby)
        if distance > 100 or index <= trip["at"]:
            return
        trip["at"] = index
        remain = len(trip["stops"]) - 1 - index
        dest = trip["stops"][-1]["name"]
        if remain == 2:
            self.speaker.say(f"还有两站就到{dest}了，请提前收拾好随身东西。")
        elif remain == 1:
            self.speaker.say(f"下一站是{dest}，请准备按铃下车。")
        elif remain == 0:
            trip["phase"] = "arrived"
            self.speaker.say(f"到{dest}了。请留意车门，慢点下车。")
        self.store.set("transit_trip", trip)
