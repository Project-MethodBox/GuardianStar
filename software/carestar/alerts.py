"""CareStar safety reporting and cloud sync. No microphone, display or network listener of its own."""
import json
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

installed = Path("/root/guardianstar-merged")
if installed.is_dir() and str(installed) not in sys.path:
    sys.path.append(str(installed))

from hardware.guardian.common import now_ms, request
from hardware.guardian.safety import FallDetector, Geofence, Safety
from hardware.guardian.storage import Store


def fresh_fix(gps):
    if gps is None or not gps.valid or not 0 <= time.time() - gps.updated <= 30:
        return None
    if gps.lat is None or gps.lon is None or not (-90 <= gps.lat <= 90 and -180 <= gps.lon <= 180):
        return None
    return {"lat": gps.lat, "lon": gps.lon, "timestamp_ms": int(gps.updated * 1000)}


class Alerts:
    def __init__(self, directory, config, speak, gps):
        base = config["cloud_url"].rstrip("/")
        addr = urlsplit(base)
        if not addr.hostname or addr.query or addr.fragment or addr.username is not None or not (
            addr.scheme == "https" or addr.scheme == "http" and addr.hostname in ("127.0.0.1", "::1", "localhost")
        ):
            raise ValueError("告警服务需要 HTTPS")
        device = config["device_id"].strip()
        self.token = config["device_token"].strip()
        if not device or len(self.token) < 24:
            raise ValueError("请检查设备 ID 和令牌")
        self.base = base
        self.device = device
        self.gps = gps
        prefix = base + "/v1/devices/" + quote(device, safe="")
        self.url = prefix + "/sync"
        self.pair_url = prefix + "/pairing"
        # SOS 外接按键：默认接 PW4/B2（GPIOB2），内部上拉，按下为低电平，长按 2 秒上报
        self.sos_pin = str(config.get("sos_gpio") or "B2").strip()
        self.sos_active = int(config.get("sos_active_level", 0)) & 1
        self.sos_hold = float(config.get("sos_hold_seconds", 2.0))
        self.store = Store(directory / "alerts.sqlite3")
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.speak = speak
        self.safety = Safety(self.store, self, lambda: fresh_fix(self.gps()))
        self.detector = FallDetector()
        self.geofence = Geofence(self.store)
        self._last_track = 0.0

    def say(self, text, **options):
        if options.get("priority") == 1:
            self.wake.set()
        try:
            self.speak(text)
        except Exception as exc:
            print("告警播报失败", type(exc).__name__, flush=True)

    def profile(self):
        value = self.store.get("profile", {})
        return value if isinstance(value, dict) else {}

    def _apply_profile(self, reply):
        """保存云端下发的家属配置（联系人、围栏、禁忌词等）"""
        if not isinstance(reply, dict):
            return False
        profile = reply.get("profile")
        version = reply.get("profile_version")
        if not isinstance(profile, dict):
            return False
        old = self.profile()
        old_version = self.store.get("profile_version", -1)
        if profile == old and (not isinstance(version, int) or version == old_version):
            return False
        self.store.set("profile", profile)
        if isinstance(version, int):
            self.store.set("profile_version", version)
        return True

    def enqueue(self, kind, data, timestamp_ms=None):
        event_id = uuid4().hex
        self.store.enqueue(event_id, kind, data, timestamp_ms)
        self.wake.set()
        return event_id

    def report(self, sensor_type, metrics):
        event = dict(trace_id=uuid4().hex, sensor_type=sensor_type, metrics=metrics,
                     source="pinecam", timestamp_ms=now_ms(), position=self.safety.location())
        self.safety.event(event)
        self.wake.set()
        return event["trace_id"]

    def sample(self, values, seconds):
        if len(values) >= 6:
            event = self.detector.sample(tuple(values[:3]), tuple(values[3:6]), seconds)
            if event:
                return self.report(**event)

    def voice(self, text):
        if not self.safety.voice(text):
            return None
        return "正在尝试通知家属。" if self.safety.busy() else "好的，已取消这次跌倒提醒。"

    def milestone(self, kind, text, position=None):
        """行程节点上报（家属端历史轨迹页展示）"""
        data = {"type": kind, "text": text, "timestamp_ms": now_ms()}
        if position is not None:
            data["position"] = position
        return self.enqueue("milestone", data)

    def family_request(self, said):
        """识别“给X发消息/说/告诉/打电话”等亲情联系请求，返回给老人的回话"""
        contacts = [c for c in (self.profile().get("contacts") or []) if isinstance(c, dict)]
        if not contacts:
            return None
        text = "".join(str(said).split()).strip("，。！？!?.")
        if not text:
            return None
        matched = None
        for contact in contacts:
            names = [contact.get("name")] + list(contact.get("aliases") or [])
            for name in names:
                if isinstance(name, str) and name.strip() and name.strip() in text:
                    if matched is None or len(name.strip()) > len(matched[0]):
                        matched = (name.strip(), contact)
        if matched is None:
            return None
        name, contact = matched
        esc = re.escape(name)
        base = {"contact_name": contact.get("name", name), "contact_id": contact.get("id", ""),
                "phone": contact.get("phone", "")}
        if re.match(r"^(?:请|麻烦|帮我)?(?:给|跟|向|呼叫|打给)?" + esc + r"(?:打个?电话|通话|呼叫)$", text):
            self.enqueue("contact_call", {**base, "call_type": "audio"})
            return "好的，已通知%s，家人会尽快联系您。" % base["contact_name"]
        msg = re.match(r"^(?:请|麻烦|帮我)?(?:给|跟|向)?" + esc
                       + r"(?:发(?:个|条|一条)?(?:消息|语音|短信)|带个?口信)(?:说|讲|内容是|内容)?(?P<content>.+)$", text)
        if msg is None:
            msg = re.match(r"^(?:请|麻烦|帮我)?告诉" + esc + r"(?:说|讲)?(?P<content>.+)$", text)
        if msg is not None:
            content = msg.group("content").strip("，。！？!?.")
            if not content:
                return None
            self.enqueue("contact_message", {**base, "content": content, "msg_type": "voice"})
            return "好的，已给%s留言：%s" % (base["contact_name"], content)
        return None

    def pairing_code(self):
        """向云端申请一次性家属绑定码，返回家属端可识别的 GS1: 前缀字符串"""
        reply = request(self.pair_url, {}, self.token, timeout=4)
        code = reply.get("code") if isinstance(reply, dict) else None
        if not isinstance(code, str) or len(code) != 48 or any(c not in "0123456789abcdefABCDEF" for c in code):
            raise ValueError("云端返回的绑定码无效")
        return "GS1:" + code.lower()

    def sync(self):
        batch = self.store.pending(50)
        reply = request(self.url, {"events": batch}, self.token, timeout=4)
        accepted = set(reply.get("accepted") or []) & {event["event_id"] for event in batch}
        if accepted:
            self.store.sent(accepted)
        if self._apply_profile(reply):
            print("家属配置已同步", flush=True)
        ack = self.store.active_alerts().intersection(reply.get("acknowledged") or [])
        if ack:
            self.safety.tick(ack)
            self.say("家属已确认收到告警。")
        return len(accepted)

    def _upload(self):
        delay = 1
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self.sync()
                delay = 1
                wait = 2 if self.safety.busy() else 15
                if self.store.pending(1):
                    wait = 1
            except Exception as exc:
                print("告警同步失败，稍后重试", type(exc).__name__, getattr(exc, "code", ""), flush=True)
                wait = delay
                delay = min(30, delay * 2)
            self.wake.wait(wait)

    def sample_location(self):
        """采样一次定位：有效时上报轨迹，并按家属配置的电子围栏检查越界"""
        fix = fresh_fix(self.gps())
        if fix is None:
            return None
        fence = self.profile().get("geofence")
        if isinstance(fence, dict):
            fault = self.geofence.update(fix, fence)
            if fault:
                self.safety.event(fault)
        now = time.time()
        if now - self._last_track >= 10.0:
            self._last_track = now
            self.enqueue("track", dict(fix), fix["timestamp_ms"])
        return fix

    def _location(self):
        while not self.stop.is_set():
            try:
                self.sample_location()
            except Exception as exc:
                print("定位上报失败", type(exc).__name__, flush=True)
            self.stop.wait(2.0)

    def _sos_gpio(self):
        """把 SOS 引脚复用为 GPIO 输入；按下电平为 sos_active 时触发"""
        from maix import gpio, pinmap

        func = next((f for f in pinmap.get_pin_functions(self.sos_pin) if f.startswith("GPIO")), None)
        if func is None:
            raise RuntimeError("引脚 %s 不支持 GPIO" % self.sos_pin)
        pinmap.set_pin_function(self.sos_pin, func)
        pull = gpio.Pull.PULL_UP if self.sos_active == 0 else gpio.Pull.PULL_DOWN
        return gpio.GPIO(func, gpio.Mode.IN, pull)

    def _monitor(self):
        # 不再注册 maix.peripheral.key，板载按键保持系统默认行为（退出应用等）
        button = None
        while not self.stop.is_set() and button is None:
            try:
                button = self._sos_gpio()
            except Exception as exc:
                print("SOS 按键不可用，稍后重试", type(exc).__name__, flush=True)
                self.stop.wait(5)
        held_since = None
        fired = False
        while not self.stop.is_set():
            try:
                now = time.monotonic()
                if button.value() == self.sos_active:
                    if held_since is None:
                        held_since = now
                    elif not fired and now - held_since >= self.sos_hold:
                        self.report("PHYSICAL_SOS", {"held_ms": int((now - held_since) * 1000)})
                        fired = True
                else:
                    held_since = None
                    fired = False
                self.safety.tick()
            except Exception as exc:
                print("告警状态处理失败", type(exc).__name__, flush=True)
            self.stop.wait(0.05)

    def _motion(self):
        while not self.stop.is_set():
            try:
                from maix.ext_dev import imu
                sensor = imu.IMU("default", mode=imu.Mode.DUAL, acc_scale=imu.AccScale.ACC_SCALE_8G)
                while not self.stop.is_set():
                    self.sample(sensor.read(), time.monotonic())
                    self.stop.wait(0.02)
            except Exception as exc:
                print("跌倒传感器不可用，稍后重试", type(exc).__name__, flush=True)
                self.stop.wait(10)

    def start(self):
        for target in (self._monitor, self._upload, self._motion, self._location):
            threading.Thread(target=target, daemon=True).start()

    def close(self):
        self.stop.set()
        self.wake.set()


def start_alerts(path, speak, gps):
    service = Alerts(path.parent, json.loads(path.read_text(encoding="utf-8-sig")), speak, gps)
    service.start()
    return service
