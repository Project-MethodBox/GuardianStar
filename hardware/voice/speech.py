"""Capture one speech segment or load a recording for ASR."""

from collections import deque
from collections.abc import Callable, Iterable
from io import BytesIO
from pathlib import Path
import wave

from ..microphone import FRAME_MS, OUTPUT_FRAME_BYTES, SAMPLE_RATE_HZ, MicrophoneConfig, open_microphone

ASR_MAX_BYTES = 8 * 1024 * 1024
ASR_MAX_SECONDS = 120
FRAMES_PER_SECOND = 1000 // FRAME_MS


class SpeechError(RuntimeError):
    pass


class NoSpeechError(SpeechError):
    pass


def segment(
    frames: Iterable[bytes],
    is_speech: Callable[[bytes], bool],
    wait_seconds: int,
    max_seconds: int,
) -> bytes:
    """Keep the lead-in and stop after 600 ms of silence or at the time limit."""
    pre_roll = deque(maxlen=15)
    recent = deque(maxlen=5)
    speech = []
    silence = 0
    for index, frame in enumerate(frames, 1):
        if len(frame) != OUTPUT_FRAME_BYTES:
            raise SpeechError("麦克风返回了不完整的 PCM 帧")
        voiced = is_speech(frame)
        if not speech:
            pre_roll.append(frame)
            recent.append(voiced)
            if sum(recent) >= 3:
                speech.extend(pre_roll)
            elif index >= wait_seconds * FRAMES_PER_SECOND:
                break
            continue

        speech.append(frame)
        silence = 0 if voiced else silence + 1
        if silence >= 600 // FRAME_MS:
            break
        if len(speech) >= max_seconds * FRAMES_PER_SECOND:
            raise SpeechError("语音超过单段时长限制，请缩短后再说")

    if not speech:
        raise NoSpeechError("未检测到语音")
    return b"".join(speech)


def audio_from_microphone(config: MicrophoneConfig, mode: int, wait: int, limit: int) -> bytes:
    try:
        import webrtcvad
    except ImportError as error:
        raise SpeechError("缺少 WebRTC VAD，请安装 hardware/voice/requirements.txt") from error
    vad = webrtcvad.Vad(mode)
    with open_microphone(config) as frames:
        pcm = segment(frames, lambda frame: vad.is_speech(frame, SAMPLE_RATE_HZ), wait, limit)

    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE_HZ, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


def audio_from_file(path: Path) -> bytes:
    with path.open("rb") as source:
        raw = source.read(ASR_MAX_BYTES + 1)
    if len(raw) > ASR_MAX_BYTES:
        raise SpeechError("WAV 文件超过 8 MiB")
    with wave.open(BytesIO(raw), "rb") as wav:
        if wav.getsampwidth() != 2 or wav.getnchannels() not in (1, 2):
            raise SpeechError("WAV 需为 16 位 PCM，单声道或双声道")
        rate = wav.getframerate()
        if rate not in (8000, 16000, 22050, 24000, 32000, 44100, 48000):
            raise SpeechError("WAV 采样率不受 DeepSeek 转写接口支持")
        count = wav.getnframes()
        if not 0 < count <= ASR_MAX_SECONDS * rate:
            raise SpeechError("WAV 时长必须大于 0 秒且不超过 120 秒")
        if len(wav.readframes(count)) != count * 2 * wav.getnchannels():
            raise SpeechError("WAV 音频数据不完整")
    return raw
