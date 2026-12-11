"""Independent safety event handling. Sensor acquisition lives on CAM2."""

from dataclasses import dataclass
import math
from threading import RLock
from uuid import uuid4

from .common import coordinates, distance_m, now_ms
from .integration import OBSTACLE_MAX_AGE_MS

FALL_PROMPT = "检测到您可能摔倒了。请问需要帮忙吗？没事请说我没事。"
SOS_PROMPT = "已收到求救请求。请尽量待在安全的地方。附近有人吗？这里有人需要帮助。"
FALL_ALARM = "检测到可能跌倒。正在尝试通知家属，请保持安全。"


def magnitude(vector):
    return math.sqrt(sum(x * x for x in vector))


class FallDetector:
    """Input is acceleration in g and gyro in degrees per second."""

    def __init__(self):
        self.phase = "upright"
        self.gravity = None
        self.deadline = 0.0
        self.still_since = None
        self.last_step_at = -10.0
        self.step_active = False
        self.steps = 0

    def sample(self, acc, gyro, seconds):
        norm = magnitude(acc)
        quiet = 0.85 <= norm <= 1.15 and magnitude(gyro) < 18
        if self.gravity is None:
            if quiet:
                self.gravity = acc
            return None
        ref = self.gravity
        denom = norm * magnitude(ref)
        cosine = sum(x * y for x, y in zip(acc, ref)) / denom if denom else 1.0
        tilt = math.degrees(math.acos(max(-1, min(1, cosine))))

        if self.phase == "fallen":
            threshold = norm > 1.17 and tilt < 30
            if threshold and not self.step_active and seconds - self.last_step_at >= 0.28:
                self.last_step_at = seconds
                self.steps += 1
            self.step_active = threshold
            if self.steps >= 5:
                self.phase = "upright"
                return {"sensor_type": "POSTURE_RECOVERED", "metrics": {"steps": self.steps}}
            return None

        if self.phase in ("drop", "impact") and seconds > self.deadline:
            self.phase = "upright"
            self.still_since = None
        if self.phase == "upright":
            if norm < 0.55:
                self.phase, self.deadline = "drop", seconds + 1.2
            elif quiet and tilt < 30:
                self.gravity = tuple(0.96 * a + 0.04 * b for a, b in zip(ref, acc))
        elif self.phase == "drop" and norm >= 2.5:
            self.phase, self.deadline = "impact", seconds + 5
            self.impact = norm
        elif self.phase == "impact":
            if not quiet or tilt <= 60:
                self.still_since = None
            elif self.still_since is None:
                self.still_since = seconds
            elif seconds - self.still_since >= 2:
                self.phase = "fallen"
                self.steps = 0
                self.step_active = False
                return {"sensor_type": "FALL_DETECT", "metrics": {
                    "impact_g": round(self.impact, 2), "tilt_angle_deg": round(tilt, 1),
                    "still_sec": round(seconds - self.still_since, 2),
                }}
        return None


@dataclass
class PendingFall:
    event: dict
    deadline: int


class Safety:
    def __init__(self, store, speaker, location):
        self.store = store
        self.speaker = speaker
        self.location = location
        self.lock = RLock()
        self.last_obstacle = None
        self.pending = None
        self.last_alarm = 0
        self.offline_open = store.active_alerts()
        self.pending_storage = store.get("pending_fall")
        self.last_obstacle_per_type = {}
        if self.pending_storage:
            self.pending = PendingFall(**self.pending_storage)

    def busy(self):
        with self.lock:
            return bool(self.offline_open or self.pending)

    def _set_pending(self, pending):
        self.pending = pending
        self.store.set("pending_fall", {"event": pending.event, "deadline": pending.deadline} if pending else None)

    def _critical(self, event, prompt):
        incident = {
            **event, "risk_level": "CRITICAL", "is_confirmed": True,
            "position": event.get("position") or self.location(),
        }
        if self.store.enqueue(event["trace_id"], "alert", incident, event["timestamp_ms"], persistent_alarm=True):
            self.offline_open.add(event["trace_id"])
            self.last_alarm = now_ms()
            self.speaker.say(prompt, priority=1, offline=True)

    def event(self, event):
        kind = event["sensor_type"]
        timestamp = event["timestamp_ms"]
        with self.lock:
            if kind == "PHYSICAL_SOS":
                if event.get("metrics", {}).get("held_ms", 0) < 2000:
                    return
                self._critical(event, SOS_PROMPT)
            elif kind == "FALL_DETECT" and not self.pending and not self.offline_open:
                if self.store.handled(event["trace_id"]):
                    return
                latest = self.last_obstacle
                if latest and 0 <= timestamp - latest["timestamp_ms"] <= 5000:
                    event = {**event, "related_obstacle": latest["trace_id"]}
                self._set_pending(PendingFall(event, now_ms() + 15_000))
                self.store.mark_handled(event["trace_id"])
                self.speaker.say(FALL_PROMPT, priority=2, offline=True)
            elif kind == "POSTURE_RECOVERED":
                if self.pending and event.get("metrics", {}).get("steps", 0) >= 5 and timestamp >= self.pending.event["timestamp_ms"]:
                    self._set_pending(None)
            elif kind in ("GEOFENCE_EXIT", "HEART_RATE_ALERT", "POSSIBLE_LOST"):
                self.store.enqueue(event["trace_id"], "alert", {
                    **event, "position": event.get("position") or self.location(), "risk_level": "HIGH",
                }, timestamp)

    def voice(self, text):
        utterance = "".join(x for x in text if x.isalnum())
        with self.lock:
            if not self.pending:
                return False
            if utterance in ("救命", "帮帮我", "需要帮忙", "我需要帮助", "我摔倒了", "我很疼"):
                self._critical(self.pending.event, FALL_ALARM)
                self._set_pending(None)
                return True
            if utterance in ("我没事", "没事", "不用", "不用帮忙", "我没摔倒"):
                self._set_pending(None)
                return True
            return False

    def obstacle(self, payload):
        ts = payload["timestamp_ms"]
        distance = payload["distance_m"]
        if type(ts) is not int or not 0 <= now_ms() - ts < OBSTACLE_MAX_AGE_MS:
            return
        if type(distance) not in (int, float) or not (distance == -1 or math.isfinite(distance) and distance > 0):
            raise ValueError("distance_m 需要是正值或 -1")
        key = payload["category"], payload["zone"]
        with self.lock:
            prev = self.last_obstacle_per_type.get(key)
            if prev and ts <= prev[0]:
                return
            if prev and ts - prev[0] < 3000 and (
                distance == prev[1] == -1 or distance > 0 and prev[1] > 0 and abs(distance - prev[1]) < 0.3
            ):
                return
            self.last_obstacle_per_type[key] = (ts, distance)
            self.last_obstacle = payload
            if not self.offline_open:
                self.speaker.say(payload["tts_text"], priority=2, offline=True, expires_ms=ts + OBSTACLE_MAX_AGE_MS)
            self.store.enqueue(payload["trace_id"], "obstacle", payload, ts)

    def tick(self, acknowledged=()):
        with self.lock:
            if acknowledged:
                self.store.acknowledge(acknowledged)
                self.offline_open.difference_update(acknowledged)
            stamp = now_ms()
            if self.pending and stamp >= self.pending.deadline:
                self._critical(self.pending.event, FALL_ALARM)
                self._set_pending(None)
            if self.offline_open and stamp - self.last_alarm >= 8000:
                self.last_alarm = stamp
                self.speaker.say(SOS_PROMPT, priority=1, offline=True)


class Geofence:
    def __init__(self, store):
        self.store = store

    def update(self, fix, fence):
        if not fence:
            return None
        center = coordinates(fence["center"])
        radius = fence["radius_m"]
        dist = distance_m(fix, center)
        previous = self.store.get("geofence_inside")
        identity = [center, radius]
        inside = previous["inside"] if previous and previous["identity"] == identity else None
        current = dist <= radius if inside is None else dist <= radius + (10 if inside else -10)
        if current != inside:
            self.store.set("geofence_inside", {"identity": identity, "inside": current})
        if inside and not current:
            return {"trace_id": uuid4().hex, "sensor_type": "GEOFENCE_EXIT", "timestamp_ms": now_ms(),
                    "position": fix, "metrics": {"distance_m": round(dist)}}
        return None
