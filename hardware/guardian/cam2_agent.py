"""Run on the OpenBMB/Sipeed CAM2, independently of the Raspberry Pi voice process."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import subprocess
from threading import Event, Lock, Thread
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, build_opener
from uuid import uuid4
import wave

from .common import NoRedirect, now_ms
from .runtime import read
from .integration import validate_call
from .safety import FallDetector
from .sensors import serial_gps
from .speech_bridge import CamMicrophone
from .storage import Store
from .uart_bridge import send as send_uart


class CamBridge:
    def __init__(self, config):
        endpoint = config["edge_url"].rstrip("/")
        parsed = urlsplit(endpoint)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("无效的树莓派接入地址")
        self.url = endpoint
        self.token = config["cam_token"]
        self.config = config
        self.store = Store(Path(config.get("state_dir", "cam-state")) / "cam.sqlite3")
        self.quit = Event()
        self.playing = Event()
        self.priority = 99
        self.speech = ThreadPoolExecutor(max_workers=1)
        self.last_position = 0.0
        self.uart_lock = Lock()
        self.serial = None

    def request(self, path, body=None, kind="application/json", seconds=2):
        req = Request(self.url + path, body, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": kind,
        })
        with build_opener(NoRedirect).open(req, timeout=seconds) as response:
            return json.loads(response.read(9_000_000))

    def store_event(self, event, snapshot=None):
        stamp = now_ms()
        trace = uuid4().hex
        event = {**event, "trace_id": trace, "timestamp_ms": stamp}
        if snapshot and event["sensor_type"] != "POSTURE_RECOVERED":
            try:
                if photo := snapshot():
                    event["photo_base64"] = base64.b64encode(photo).decode("ascii")
            except Exception as error:
                print(f"现场抓拍暂不可用（{type(error).__name__}）", flush=True)
        self.store.enqueue(trace, "sensor", event, stamp)

    def sensor_tx(self, payload, frame_id=None):
        uart = self.config.get("bridge_uart", {})
        if not uart.get("serial_device"):
            self.request("/v1/sensor", json.dumps(payload).encode())
            return
        # Keep bulk JPEG traffic on IP. A link failure still allows the event itself over UART.
        if payload.get("photo_base64"):
            try:
                self.request("/v1/sensor", json.dumps(payload).encode(), seconds=0.5)
                return
            except (OSError, ValueError):
                payload = {key: value for key, value in payload.items() if key != "photo_base64"}
        try:
            self.uart_tx("sensor", payload, frame_id)
        except OSError:
            self.request("/v1/sensor", json.dumps(payload).encode(), seconds=1)

    def uart_tx(self, kind, payload, frame_id=None):
        import serial

        uart = self.config["bridge_uart"]
        with self.uart_lock:
            try:
                if self.serial is None:
                    self.serial = serial.Serial(uart["serial_device"], uart["baud_rate"], timeout=0.15, write_timeout=0.3)
                send_uart(self.serial, kind, payload, frame_id)
            except OSError:
                if self.serial is not None:
                    self.serial.close()
                    self.serial = None
                raise

    def obstacle_tx(self, payload):
        intent, _, trace = validate_call(payload)
        if intent not in ("OBSTACLE_ALERT", "VISUAL_STATUS"):
            raise ValueError("仅接受避障联调消息")
        if self.config.get("bridge_uart", {}).get("serial_device"):
            self.uart_tx("call", payload, trace)
        else:
            self.request("/v1/obstacle", json.dumps(payload).encode(), seconds=1)

    def deliver(self):
        while not self.quit.is_set():
            pending = self.store.pending(10)
            for item in pending:
                try:
                    self.sensor_tx(item["data"], item["event_id"])
                except (OSError, ValueError):
                    break
                self.store.sent([item["event_id"]])
            self.quit.wait(0.2 if pending else 0.5)

    def report_position(self, fix):
        stamp = monotonic()
        if stamp - self.last_position < 1.0:
            return
        self.last_position = stamp
        payload = {"sensor_type": "POSITION", "position": fix}
        try:
            self.sensor_tx(payload)
        except (OSError, ValueError):
            pass

    def upload(self, raw):
        try:
            self.request("/v1/audio", raw, "audio/wav", seconds=80)
        except (OSError, ValueError):
            pass

    def update_scene(self, snapshot):
        while not self.quit.wait(2):
            try:
                result = self.request("/v1/scene-target")
                if result.get("alert_id") and (jpeg := snapshot()) and len(jpeg) <= 500_000:
                    payload = {"alert_id": result["alert_id"], "photo_base64": base64.b64encode(jpeg).decode("ascii")}
                    self.request("/v1/scene", json.dumps(payload).encode())
            except (OSError, ValueError, KeyError):
                pass

    def playback(self):
        process = None
        cursor = ""
        local_play = 0.0
        try:
            while not self.quit.is_set():
                if process and process.poll() is not None:
                    process = None
                    self.playing.clear()
                    self.priority = 99
                try:
                    status = self.request("/v1/playback?after=" + quote(cursor), seconds=0.5)
                except (OSError, ValueError):
                    status = {}
                    local = self.config.get("offline_sos_wav")
                    pending = self.store.pending(20)
                    has_sos = any(event["data"]["sensor_type"] == "PHYSICAL_SOS" for event in pending)
                    unreported_fall = any(event["data"]["sensor_type"] == "FALL_DETECT"
                                          and now_ms() - event["timestamp_ms"] >= 15_000 for event in pending)
                    recovered = any(event["data"]["sensor_type"] == "POSTURE_RECOVERED" for event in pending)
                    if local and (has_sos or unreported_fall and not recovered) and not process and monotonic() - local_play >= 8:
                        local_play = monotonic()
                        process = subprocess.Popen(["aplay", "-q", str(local)])
                        self.priority = 1
                        self.playing.set()
                if status and status["id"] != cursor and (not process or status["priority"] <= self.priority):
                    if process:
                        process.terminate()
                        process.wait(timeout=2)
                    cursor = status["id"]
                    self.priority = status["priority"]
                    self.playing.set()
                    process = subprocess.Popen(["aplay", "-q"], stdin=subprocess.PIPE)
                    data = base64.b64decode(status["wav"], validate=True)
                    Thread(target=process.communicate, args=(data,), daemon=True).start()
                self.quit.wait(0.08)
        finally:
            if process and process.poll() is None:
                process.terminate()
            self.playing.clear()


def obstacle_server(bridge, port):
    class Ingress(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/obstacle":
                self.send_error(404)
                return
            try:
                count = int(self.headers.get("Content-Length", 0))
                if not 0 < count <= 2048:
                    raise ValueError("invalid length")
                self.connection.settimeout(1)
                bridge.obstacle_tx(json.loads(self.rfile.read(count)))
            except (KeyError, TypeError, ValueError):
                self.send_error(400)
                return
            except OSError:
                self.send_error(503)
                return
            self.send_response(202)
            self.end_headers()

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Ingress) as server:
        server.timeout = 0.5
        while not bridge.quit.is_set():
            server.handle_request()


def main():
    parser = argparse.ArgumentParser(description="松果 CAM2 原生外设桥接")
    parser.add_argument("config", type=Path)
    arguments = parser.parse_args()
    from maix import app, audio, camera, display, image
    from maix.ext_dev import imu
    from maix.peripheral import key

    config = read(arguments.config)
    bridge = CamBridge(config)
    motion = FallDetector()
    sensor = imu.IMU("default", mode=imu.Mode.DUAL, acc_scale=imu.AccScale.ACC_SCALE_8G)
    capture = camera.Camera(320, 240) if config.get("own_camera", False) else None
    screen = display.Display() if config.get("show_heart_rate", False) else None

    camera_lock = Lock()

    def snapshot():
        if capture:
            with camera_lock:
                return bytes(capture.read().to_jpeg().to_bytes())
        file = config.get("shared_snapshot")
        if file:
            path = Path(file)
            if path.is_file() and 0 <= now_ms() - path.stat().st_mtime_ns // 1_000_000 <= 1500:
                return path.read_bytes()
        return None

    pressed = Event()
    key_code = config["sos_key_code"]

    def press(button, state):
        if int(button) == key_code and state == key.State.KEY_LONG_PRESSED:
            pressed.set()

    button = key.Key(callback=press, long_press_time=2000)
    for target in (bridge.deliver, bridge.playback):
        Thread(target=target, daemon=True).start()

    Thread(target=obstacle_server, args=(bridge, config.get("obstacle_local_port", 8091)), daemon=True).start()

    if config.get("scene_updates", False):
        Thread(target=bridge.update_scene, args=(snapshot,), daemon=True).start()

    gps = config.get("gps", {})
    if gps.get("serial_device"):
        Thread(target=serial_gps, args=(gps, bridge.quit, bridge.report_position), daemon=True).start()

    def capture_audio():
        recorder = audio.Recorder(sample_rate=16000, channel=1)
        detector = CamMicrophone(config.get("mic_rms_gate", 350))
        while not bridge.quit.is_set():
            frame = bytes(recorder.record(20))
            if bridge.playing.is_set():
                detector.reset()
                continue
            clip = detector.accept(frame)
            if clip and (not hasattr(bridge, "upload_job") or bridge.upload_job.done()):
                bridge.upload_job = bridge.speech.submit(bridge.upload, clip)

    if config.get("use_builtin_mic", True):
        Thread(target=capture_audio, daemon=True).start()
    display_at = 0.0
    try:
        while not app.need_exit():
            stamp = monotonic()
            if pressed.is_set():
                pressed.clear()
                bridge.store_event({"sensor_type": "PHYSICAL_SOS", "metrics": {"held_ms": 2000}}, snapshot)
            values = sensor.read()
            if len(values) >= 6:
                if event := motion.sample(tuple(values[:3]), tuple(values[3:6]), stamp):
                    bridge.store_event(event, snapshot)
            if screen and stamp - display_at >= 1:
                display_at = stamp
                try:
                    result = bridge.request("/v1/display", seconds=0.15)
                    if result:
                        canvas = image.Image(screen.width(), screen.height())
                        canvas.draw_string(20, 60, f"Heart rate {result['bpm']} bpm", image.COLOR_WHITE, scale=1.3)
                        screen.show(canvas)
                except (OSError, ValueError):
                    pass
            sleep(0.02)
    finally:
        bridge.quit.set()
        bridge.speech.shutdown(wait=False, cancel_futures=True)
        button.close()


if __name__ == "__main__":
    main()
