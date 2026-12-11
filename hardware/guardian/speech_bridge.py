"""Small local speech segmenter for the CAM2 microphone."""

from array import array
from collections import deque
from io import BytesIO
from sys import byteorder
import wave

RATE = 16000
FRAME_BYTES = 640


class CamMicrophone:
    def __init__(self, gate):
        self.gate = gate
        self.reset()

    def reset(self):
        self.pending = bytearray()
        self.history = deque(maxlen=12)
        self.activity = deque(maxlen=5)
        self.clip = []
        self.silence = 0

    def accept(self, fragment):
        self.pending.extend(fragment)
        while len(self.pending) >= FRAME_BYTES:
            frame = bytes(self.pending[:FRAME_BYTES])
            del self.pending[:FRAME_BYTES]
            signed = array("h")
            signed.frombytes(frame)
            if byteorder != "little":
                signed.byteswap()
            mean = sum(signed) / len(signed)
            voiced = sum((sample - mean) ** 2 for sample in signed) >= self.gate ** 2 * len(signed)
            if not self.clip:
                self.history.append(frame)
                self.activity.append(voiced)
                if sum(self.activity) >= 3:
                    self.clip.extend(self.history)
                continue
            self.clip.append(frame)
            self.silence = 0 if voiced else self.silence + 1
            if self.silence >= 30:
                pcm = b"".join(self.clip)
                self.reset()
                out = BytesIO()
                with wave.open(out, "wb") as file:
                    file.setparams((1, 2, RATE, 0, "NONE", ""))
                    file.writeframes(pcm)
                return out.getvalue()
            if len(self.clip) >= 750:
                self.reset()
        return None
