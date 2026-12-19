"""Raspberry Pi service for cloud sync, speech, application consumers and safety."""

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic
import tomllib
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4

from ..voice.__main__ import HERE as VOICE_CONFIG
from ..voice.deepseek import DeepSeek, DeepSeekError
from ..voice.router_client import RemoteRouter
from ..voice.intent_router import IntentRouter, RoutingError, load_applications
from .audio import OfflineKeywords, Speaker
from .bus import Bus
from .common import coordinates, now_ms, request
from .elderly_navigation import format_context_summary
from .gtfs import Gtfs
from .integration import navigation_context, validate_call
from .memory import EXTRACT, Graph, normalized
from .safety import Geofence, Safety
from .sensors import Location, qmc5883l, receive_heart_rate, serial_gps
from .uart_bridge import serve as serve_cam_uart
from .storage import Store
from .transit import Transit

HERE = Path(__file__).resolve().parent


def read(path):
    with path.open("rb") as file:
        return tomllib.load(file)


class Runtime:
    def __init__(self, settings, secrets, voice_settings, voice_secrets, *, speaker=None, provider=None):
        self.config = settings
        self.edge = settings["edge"]
        self.secrets = secrets
        self.stop = Event()
        self.nudge = Event()
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.voice_lock = Lock()
        self.audio_state_lock = Lock()
        self.sensor_lock = Lock()
        self.clarification = None
        self.offline_chat_until = 0
        self.memory_retry_at = 0
        self.last_track = 0
        self.last_compass = None
        self.last_heart = 0
        self.last_cloud_ok = 0
        self.scene_last = {}
        self.heart_abnormal_since = None
        self.heart_alert_sent = False
        directory = HERE / self.edge["state_dir"]
        self.store = Store(directory / "device.sqlite3")
        self.graph = Graph(directory, self.store)
        self.location = Location(settings["gps"]["fix_max_age_seconds"])
        self.speaker = speaker or Speaker(settings["audio"], secrets.get("voxcpm_token", ""))
        self.safety = Safety(self.store, self.speaker, self.location.current)
        self.geofence = Geofence(self.store)
        transit = settings["transit"]
        transit = dict(transit)
        token = secrets.get("transit_token", "")
        feed = None
        if transit.get("gtfs_static_zip") and transit.get("gtfs_realtime_url"):
            transit["gtfs_static_zip"] = HERE / transit["gtfs_static_zip"]
            feed = Gtfs(transit, token)
        self.transit = Transit(self.store, self.speaker, self.location.current, transit["endpoint"], token, feed)
        self.applications = load_applications(VOICE_CONFIG / "applications.toml")
        router_cfg = voice_settings.get("router", {})
        minimum = router_cfg.get("minimum_score", voice_settings["deepseek"]["minimum_score"])
        self.router = IntentRouter(self.applications, minimum)
        self.bus = Bus(secrets.get("amqp_url", self.edge["amqp_url"]), self.applications)
        if not self.bus.url:
            # Single-board mode (PineCAM): no broker on device, deliver in-process.
            self.bus.local_handler = self.handle_call
        self.provider = provider
        if provider is None and (key := voice_secrets.get("deepseek", {}).get("api_key")):
            api = voice_settings["deepseek"]
            self.provider = DeepSeek(key, api["model"], api["timeout_seconds"])
        elif provider is None and router_cfg.get("endpoint"):
            self.provider = RemoteRouter(
                router_cfg["endpoint"],
                voice_secrets.get("router", {}).get("token", ""),
                router_cfg.get("timeout_seconds", 10),
            )
        audio = settings["audio"]
        model = audio.get("vosk_model_dir")
        self.keywords = OfflineKeywords(HERE / model if model else None, audio["wake_phrase"])

    def profile(self):
        return self.store.get("profile", {})

    def navigation_context(self):
        result = navigation_context(self.profile(), self.location.current(), self.safety.busy(),
                                    self.store.get("profile_version", 0))
        compass = self.last_compass
        result["compass"] = compass if compass and now_ms() - compass["timestamp_ms"] <= 3000 else None
        result["elderly"] = format_context_summary(result)
        return result

    def position(self, sample):
        fix = self.location.update(sample)
        with self.sensor_lock:
            stamp = now_ms()
            if stamp - self.last_track >= self.config["gps"]["report_seconds"] * 1000:
                self.store.enqueue(uuid4().hex, "track", fix, stamp)
                self.last_track = stamp
            self.transit.update(fix)
            fault = self.geofence.update(fix, self.profile().get("geofence"))
        if fault:
            self.safety.event(fault)
            self.nudge.set()

    def heart(self, bpm):
        if type(bpm) is not int or not 0 < bpm < 65536:
            raise ValueError("无效的心率广播值")
        cfg = self.config["heart_rate"]
        stamp = now_ms()
        with self.sensor_lock:
            self.store.set("heart_rate", {"bpm": bpm, "timestamp_ms": stamp})
            if stamp - self.last_heart >= cfg["sync_seconds"] * 1000:
                self.store.enqueue(uuid4().hex, "heart_rate", {"bpm": bpm}, stamp)
                self.last_heart = stamp
            low, high = cfg.get("low_bpm"), cfg.get("high_bpm")
            abnormal = (low is not None and bpm < low) or (high is not None and bpm > high)
            if not abnormal:
                self.heart_abnormal_since = None
                self.heart_alert_sent = False
            elif self.heart_abnormal_since is None:
                self.heart_abnormal_since = stamp
            elif not self.heart_alert_sent and stamp - self.heart_abnormal_since >= 30_000:
                self.heart_alert_sent = True
                self.safety.event({"trace_id": uuid4().hex, "sensor_type": "HEART_RATE_ALERT",
                                   "timestamp_ms": stamp, "metrics": {"bpm": bpm}})
                self.nudge.set()

    def receive_sensor(self, data):
        if not isinstance(data, dict):
            raise ValueError("事件需要是对象")
        kind = data["sensor_type"]
        if kind == "HEART_RATE":
            self.heart(data["metrics"]["bpm"])
            return
        if kind == "POSITION":
            self.position(data["position"])
            return
        if kind not in ("PHYSICAL_SOS", "FALL_DETECT", "POSTURE_RECOVERED"):
            raise ValueError("未注册的松果事件")
        if not isinstance(data["trace_id"], str) or not 1 <= len(data["trace_id"]) <= 100 or type(data["timestamp_ms"]) is not int:
            raise ValueError("无效的事件 ID 或时间戳")
        if not isinstance(data.get("metrics", {}), dict):
            raise ValueError("无效的传感器读数")
        photo = data.get("photo_base64")
        if photo:
            image = base64.b64decode(photo, validate=True)
            if len(image) > 900_000 or not image.startswith(b"\xff\xd8"):
                raise ValueError("现场图片需为 JPEG，且不超过 900 KB")
        self.safety.event(data)
        self.nudge.set()

    def scene_target(self):
        if now_ms() - self.last_cloud_ok > 12_000:
            return None
        ids = self.store.active_alerts()
        return min(ids) if ids else None

    def receive_scene(self, data):
        key = data["alert_id"]
        if not isinstance(key, str) or key != self.scene_target():
            raise ValueError("当前告警无需场景画面")
        picture = data["photo_base64"]
        jpg = base64.b64decode(picture, validate=True)
        if len(jpg) > 500_000 or not jpg.startswith(b"\xff\xd8"):
            raise ValueError("场景帧需要为不超过 500 KB 的 JPEG")
        with self.sensor_lock:
            stamp = now_ms()
            if stamp - self.scene_last.get(key, 0) >= 1500:
                self.store.replace_pending_scene(key, picture, stamp)
                self.scene_last = {key: stamp}
                self.nudge.set()

    def voice_audio(self, wav):
        localspeech = self.keywords.decode(wav)
        if self.safety.busy():
            return {"status": "safety", "confirmed": self.safety.voice(localspeech)}
        if not self.provider:
            return self._offline_conversation(wav, localspeech)
        if not self.voice_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            try:
                text = self.provider.transcribe(wav)
            except DeepSeekError:
                return self._offline_conversation(wav, localspeech)
            if not text or self.safety.busy():
                return {"status": "idle"}
            return self.voice_text(text)
        finally:
            self.voice_lock.release()

    def _offline_conversation(self, wav, keywords):
        if self.keywords.wake in keywords:
            self.speaker.say("我在。您可以先和我聊聊天。", offline=True)
            self.offline_chat_until = monotonic() + 60
            return {"status": "offline_awake"}
        if monotonic() > self.offline_chat_until:
            return {"status": "offline"}
        text = self.keywords.decode(wav, full=True)
        if text and not self.safety.busy():
            taboo = self.profile().get("taboo_terms", [])
            self.graph.cache_dialogue(text, taboo)
            self.offline_chat_until = monotonic() + 60
            self.speaker.say("我在听。您愿意再说一点吗？", offline=True)
            return {"status": "offline_companion"}
        return {"status": "offline"}

    def voice_text(self, text):
        now = monotonic()
        previous = self.clarification
        if previous and now <= previous[0]:
            data = {"original": previous[1], "question": previous[2], "answer": text}
            raw = previous[1] + "\n" + text
        else:
            data, raw = {"original": text}, text
        self.clarification = None
        if normalized(text).strip("，。！？") == normalized(self.keywords.wake):
            self.speaker.say("我在，您请说。", offline=True)
            return {"status": "awake"}
        if self.provider is None:
            return {"status": "no_classifier"}
        decision = self.router.interpret(self.provider.classify(self.router.system_prompt, data), raw)
        if self.safety.busy():
            return {"status": "safety"}
        if decision.status == "clarify":
            if "answer" not in data:
                self.clarification = (now + 30, text, decision.question)
            self.speaker.say(decision.question)
        elif decision.call:
            self.bus.publish(decision.call)
        else:
            self.speaker.say("这件事我暂时还帮不上忙。")
        return {"status": decision.status, "intent": decision.call.intent if decision.call else None}

    def _remember(self, text, pending_key=None):
        try:
            extraction = self.provider.classify(EXTRACT, {"text": text}, max_tokens=1500)
            self.graph.remember(extraction, self.profile().get("taboo_terms", []))
            if pending_key:
                self.graph.remove_dialogue(pending_key)
            self.nudge.set()
        except (DeepSeekError, ValueError, TypeError):
            print("本轮记忆整理暂未完成", flush=True)

    def companion(self, text):
        taboo = self.profile().get("taboo_terms", [])
        memories = self.graph.recall(text, taboo)
        reply = "我在听。您愿意再说说那时的事吗？"
        if self.provider and not any(normalized(term) in normalized(text) for term in taboo if term):
            try:
                result = self.provider.classify(
                    "用简短、自然的中文回应老人。回忆仅用于提问，不把推断当成事实。只输出含 reply 的 JSON。",
                    {"utterance": text, "memories": memories},
                )
                proposed = result.get("reply")
                if isinstance(proposed, str) and proposed and not any(
                    normalized(term) in normalized(proposed) for term in taboo if term
                ):
                    reply = proposed
                self.pool.submit(self._remember, text)
            except DeepSeekError:
                pass
        self.speaker.say(reply, offline=self.provider is None)

    def _contacts(self, intent, slots, trace):
        names = self.profile().get("contacts", [])
        allowed = [value for value in names if slots["target_name"] in (value.get("name"), *value.get("aliases", []))]
        if len(allowed) != 1:
            self.speaker.say("我还不能确认您要联系哪一位家人。请再说清楚一点。")
            return
        contact = allowed[0]
        data = {**slots, "contact_name": contact["name"], "contact_id": contact.get("id"),
                "phone": contact.get("phone")}
        kind = "contact_message" if intent == "MSG_CONTACT" else "contact_call"
        self.store.enqueue(trace, kind, data)
        self.speaker.say("我已记录，联网后会同步给家属。")
        self.nudge.set()

    def handle_call(self, call):
        intent, slots, trace = validate_call(call)
        if self.store.handled(trace):
            return
        if intent == "OBSTACLE_ALERT":
            self.safety.obstacle({**slots, "trace_id": trace})
        elif intent == "VISUAL_STATUS":
            previous = self.store.get("visual_status", {})
            stamp = slots["timestamp_ms"]
            if previous.get("timestamp_ms", 0) < stamp <= now_ms() + 2000:
                self.store.set("visual_status", slots)
        elif intent == "BUS_QUERY":
            reply = self.transit.query(slots)
            self.store.enqueue(trace, "milestone", {"type": "BUS_INFORMATION", **reply})
            if slots.get("reply_queue"):
                self.bus.reply(slots["reply_queue"], {**reply, "trace_id": trace, "intent": "BUS_INFORMATION"})
            elif not self.safety.busy():
                self.speaker.say(reply["text"])
        elif intent == "BUS_TRIP_START":
            self.transit.start_trip(slots)
        elif intent == "BUS_TRIP_BOARDED":
            self.transit.boarded()
        elif intent == "TTS_BROADCAST":
            priority = slots.get("priority", 3)
            if priority == 1 or not self.safety.busy():
                self.speaker.say(slots["text"], priority=priority, offline=priority < 3, expires_ms=slots.get("expires_ms"))
        elif intent == "NAV_SPEAK" and not self.safety.busy():
            self.speaker.say(slots["text"], expires_ms=slots.get("expires_ms"))
        elif intent == "NAV_PLAY_GUIDE" and not self.safety.busy():
            self._guide(slots["guide_id"])
        elif intent == "NAV_MILESTONE":
            self.store.enqueue(trace, "milestone", slots, slots.get("timestamp_ms"))
        elif intent == "POSSIBLE_LOST":
            self.safety.event({**slots, "sensor_type": intent, "trace_id": trace})
            self.nudge.set()
        elif intent in ("MSG_CONTACT", "CALL_CONTACT"):
            if self.safety.busy():
                return
            self._contacts(intent, slots, trace)
        elif intent == "COMPANION_CHAT":
            if self.safety.busy():
                return
            self.companion(call["raw_text"])
        self.store.mark_handled(trace)

    def _guide(self, guide_id):
        for guide in self.profile().get("guides", []):
            if guide.get("id") == guide_id:
                recorded = guide.get("audio_base64")
                if recorded:
                    self.speaker.say("", wav=base64.b64decode(recorded, validate=True))
                elif guide.get("text"):
                    self.speaker.say(guide["text"])
                return

    def synchronize(self):
        base = self.edge.get("cloud_url", "").rstrip("/")
        token = self.secrets.get("device_token", "")
        if not base or not token:
            return
        graph_events = self.graph.changes(self.profile().get("taboo_terms", []))
        device_events = self.store.pending(100 - len(graph_events))
        if device_events:
            priority = {"alert": 0, "obstacle": 1}
            device_events.sort(key=lambda event: priority.get(event["kind"], 2))
            if any(event["kind"] == "alert" for event in device_events):
                graph_events = []  # Deliver emergency payloads independently of memoir traffic.
        remote = f"{base}/v1/devices/{quote(self.edge['device_id'], safe='')}/sync"
        batch = []
        available = 5_000_000
        for event in device_events + graph_events:
            length = len(json.dumps(event, ensure_ascii=False).encode())
            if length > available:
                continue
            batch.append(event)
            available -= length
        reply = request(remote, {"events": batch}, token, timeout=3)
        self.last_cloud_ok = now_ms()
        accepted = set(reply["accepted"])
        self.store.sent(accepted.intersection(event["event_id"] for event in device_events))
        self.graph.synced(accepted.intersection(event["event_id"] for event in graph_events))
        self.store.set("profile", reply["profile"])
        self.store.set("profile_version", reply["profile_version"])
        self.safety.tick(reply["acknowledged"])

    def _sync_loop(self):
        while not self.stop.is_set():
            self.nudge.wait(self.edge["cloud_sync_seconds"])
            self.nudge.clear()
            if self.provider and monotonic() >= self.memory_retry_at:
                if pending := self.graph.next_dialogue():
                    self.memory_retry_at = monotonic() + 45
                    key, text = pending
                    taboo = self.profile().get("taboo_terms", [])
                    if any(normalized(term) in normalized(text) for term in taboo if term):
                        self.graph.remove_dialogue(key)
                    else:
                        self.pool.submit(self._remember, text, key)
            try:
                self.synchronize()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"云端同步稍后重试（{type(exc).__name__}）", flush=True)

    def _safety_loop(self):
        while not self.stop.wait(0.2):
            self.safety.tick()

    def _update_compass(self, sample):
        self.last_compass = sample

    def start(self):
        workers = [(self.bus.serve, (self.stop, self.handle_call)), (self._sync_loop, ()), (self._safety_loop, ())]
        gps = self.config["gps"]
        cam_uart = self.config.get("cam_uart", {})
        if gps.get("serial_device") and gps["serial_device"] == cam_uart.get("serial_device"):
            raise ValueError("GPS 和 CAM 桥接需要各自独立的串口设备")
        if gps.get("serial_device"):
            workers.append((serial_gps, (gps, self.stop, self.position)))
        if cam_uart.get("serial_device"):
            workers.append((serve_cam_uart, (cam_uart, self.stop, self.handle_call, self.receive_sensor)))
        compass = self.config.get("compass", {})
        if compass.get("enabled"):
            workers.append((qmc5883l, (compass, self.stop, self._update_compass)))
        if address := self.config["heart_rate"].get("address"):
            workers.append((asyncio.run, (receive_heart_rate(address, self.stop, self.heart),)))
        for target, args in workers:
            Thread(target=target, args=args, daemon=True).start()

    def close(self):
        self.stop.set()
        self.nudge.set()
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.speaker.close()


class EdgeServer(ThreadingHTTPServer):
    def __init__(self, runtime):
        self.runtime = runtime
        host = runtime.edge["listen_host"]
        if host not in ("127.0.0.1", "localhost") and len(runtime.secrets.get("cam_token", "")) < 24:
            raise ValueError("非回环监听需要至少 24 字符的 cam_token")
        super().__init__((host, runtime.edge["listen_port"]), Ingest)


class Ingest(BaseHTTPRequestHandler):
    def _send(self, status, answer):
        data = json.dumps(answer, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        token = self.server.runtime.secrets.get("cam_token", "")
        value = self.headers.get("Authorization", "")
        return hmac.compare_digest(value.encode(), ("Bearer " + token).encode()) if token else self.client_address[0] == "127.0.0.1"

    def do_GET(self):
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
        elif urlsplit(self.path).path == "/v1/display":
            self._send(200, self.server.runtime.store.get("heart_rate", {}))
        elif urlsplit(self.path).path == "/v1/navigation/context":
            self._send(200, self.server.runtime.navigation_context())
        elif urlsplit(self.path).path == "/v1/obstacles/status":
            state = self.server.runtime.store.get("visual_status")
            self._send(200, {"contract_version": "2.1", "server_time_ms": now_ms(), "visual": state})
        elif urlsplit(self.path).path == "/v1/scene-target":
            self._send(200, {"alert_id": self.server.runtime.scene_target()})
        elif urlsplit(self.path).path == "/v1/playback":
            cursor = parse_qs(urlsplit(self.path).query).get("after", [""])[0]
            self._send(200, self.server.runtime.speaker.playback(cursor))
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self):
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        runtime = self.server.runtime
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1_500_000:
                raise ValueError("invalid body length")
            self.connection.settimeout(5)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("incomplete body")
            if self.path == "/v1/sensor":
                runtime.receive_sensor(json.loads(raw))
                self._send(202, {"status": "accepted"})
            elif self.path == "/v1/scene":
                runtime.receive_scene(json.loads(raw))
                self._send(202, {"status": "accepted"})
            elif self.path == "/v1/obstacle":
                data = json.loads(raw)
                if not isinstance(data, dict) or data.get("intent") not in ("OBSTACLE_ALERT", "VISUAL_STATUS"):
                    raise ValueError("invalid obstacle intent")
                runtime.handle_call(data)
                self._send(202, {"status": "accepted"})
            elif self.path == "/v1/audio" and raw.startswith(b"RIFF"):
                self._send(200, runtime.voice_audio(raw))
            elif self.path == "/v1/audio/text":
                data = json.loads(raw)
                text = data.get("text") if isinstance(data, dict) else None
                if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                    raise ValueError("invalid text")
                if not runtime.voice_lock.acquire(blocking=False):
                    self._send(200, {"status": "busy"})
                else:
                    try:
                        self._send(200, runtime.voice_text(text.strip()))
                    finally:
                        runtime.voice_lock.release()
            else:
                self._send(404, {"error": "not_found"})
        except (KeyError, TypeError, ValueError, OSError):
            self._send(400, {"error": "invalid_request"})
        except (RoutingError, DeepSeekError):
            self._send(503, {"error": "service_unavailable"})

    def log_message(self, _format, *_args):
        pass
