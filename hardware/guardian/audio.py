"""VoxCPM2 output with local synthesis for emergency playback."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from queue import PriorityQueue
import base64
import subprocess
from threading import Event, Lock, Thread
from uuid import uuid4

from .common import now_ms, request


class Speaker:
    def __init__(self, config, token=""):
        self.config = config
        self.token = token
        self.queue = PriorityQueue()
        self.sequence = count()
        self.lock = Lock()
        self.process = None
        self.remote_items = deque(maxlen=16)
        self.priority = 99
        self.priority_epoch = 0
        self.closed = False
        self.preparation = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-synthesis")
        self.worker = Thread(target=self._play, daemon=True)
        self.worker.start()

    def say(self, text, priority=3, offline=False, expires_ms=None, wav=None):
        done = Event()
        with self.lock:
            epoch = self.priority_epoch
            if self.closed:
                done.set()
                return done
            if priority < 3:
                self.priority_epoch += 1
                if self.priority > priority and self.process and self.process.poll() is None:
                    self.process.terminate()
            if priority < 3:
                self.queue.put((priority, next(self.sequence), text, wav, expires_ms, done, self.priority_epoch))
                return done
        self.preparation.submit(self._prepare, text, wav, offline, expires_ms, done, epoch)
        return done

    def _prepare(self, text, wav, offline, expires_ms, done, epoch):
        endpoint = self.config.get("voxcpm_endpoint")
        if endpoint and not offline and wav is None:
            try:
                wav = request(endpoint, {"model": "openbmb/VoxCPM2", "input": text,
                                         "voice": self.config.get("vox_voice", "default"),
                                         "response_format": "wav"}, self.token, timeout=12, raw=True)
            except (OSError, ValueError):
                pass
        with self.lock:
            if not self.closed and epoch == self.priority_epoch:
                self.queue.put((3, next(self.sequence), text, wav, expires_ms, done, epoch))
            else:
                done.set()

    def playback(self, after):
        stamp = now_ms()
        with self.lock:
            items = list(self.remote_items)
            for index, item in enumerate(items):
                if item["id"] == after:
                    items = items[index + 1:]
                    break
            self.remote_items = deque((item for item in items if item["expires_ms"] > stamp), maxlen=16)
            return dict(self.remote_items[0]) if self.remote_items else {}

    def _play(self):
        while True:
            priority, _, text, wav, expires, done, epoch = self.queue.get()
            if text is None:
                done.set()
                return
            try:
                if expires is not None and now_ms() >= expires:
                    continue
                if wav is None:
                    wav = subprocess.run(
                        ["espeak-ng", "-v", self.config.get("offline_voice", "cmn"),
                         "-s", "125", "--stdout", "--", text],
                        capture_output=True, timeout=3, check=True,
                    ).stdout
                with self.lock:
                    if priority == 3 and epoch != self.priority_epoch or self.closed:
                        continue
                    if expires is not None and now_ms() >= expires:
                        continue
                    if self.config.get("output", "cam") == "cam":
                        item = {
                            "id": uuid4().hex, "priority": priority,
                            "expires_ms": expires or now_ms() + 15_000,
                            "wav": base64.b64encode(wav).decode("ascii"),
                        }
                        if priority < 3:
                            items = [entry for entry in self.remote_items if entry["priority"] <= priority]
                            self.remote_items = deque([*items, item], maxlen=16)
                        else:
                            self.remote_items.append(item)
                        continue
                    self.process = subprocess.Popen(
                        ["aplay", "-q", "-D", self.config.get("alsa_output", "default")],
                        stdin=subprocess.PIPE,
                    )
                    self.priority = priority
                    process = self.process
                try:
                    process.communicate(wav, timeout=60)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
            except (OSError, subprocess.SubprocessError) as error:
                print(f"本地播报失败（{type(error).__name__}）", flush=True)
            finally:
                with self.lock:
                    self.process = None
                    self.priority = 99
                done.set()

    def close(self):
        with self.lock:
            self.closed = True
            if self.process and self.process.poll() is None:
                self.process.terminate()
            self.queue.put((0, next(self.sequence), None, None, None, Event(), 0))
        self.preparation.shutdown(wait=False, cancel_futures=True)
        self.worker.join(4)


class OfflineKeywords:
    def __init__(self, model_path, wake):
        self.wake = wake
        self.model = None
        if model_path:
            from vosk import Model, SetLogLevel
            SetLogLevel(-1)
            self.model = Model(str(model_path))

    def decode(self, wav, *, full=False):
        if not self.model:
            return ""
        import io
        import json
        import wave
        from vosk import KaldiRecognizer

        with wave.open(io.BytesIO(wav), "rb") as source:
            if (source.getframerate(), source.getsampwidth(), source.getnchannels()) != (16000, 2, 1):
                return ""
            grammar = [self.wake, "我没事", "没事", "不用", "不用帮忙", "我没摔倒",
                       "救命", "帮帮我", "需要帮忙", "我需要帮助", "我摔倒了", "我很疼", "[unk]"]
            if full:
                recognizer = KaldiRecognizer(self.model, 16000)
            else:
                recognizer = KaldiRecognizer(self.model, 16000, json.dumps(grammar, ensure_ascii=False))
            parts = []
            while data := source.readframes(4000):
                if recognizer.AcceptWaveform(data):
                    parts.append(json.loads(recognizer.Result()).get("text", ""))
            parts.append(json.loads(recognizer.FinalResult()).get("text", ""))
            return "".join(parts).replace(" ", "").replace("[unk]", "")
