"""Capture INMP441 audio from ALSA as 20 ms mono PCM frames."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import struct
import subprocess
import sys
import tomllib
import wave

SAMPLE_RATE_HZ = 16_000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE_HZ * FRAME_MS // 1_000
INPUT_FRAME_BYTES = SAMPLES_PER_FRAME * 2 * 4
OUTPUT_FRAME_BYTES = SAMPLES_PER_FRAME * 2
# The microphone may output zeros for 2**18 clocks (256 ms at 1.024 MHz).
STARTUP_FRAMES = 300 // FRAME_MS
DEFAULT_CONFIG = Path(__file__).with_name("microphone.toml")


class MicrophoneError(RuntimeError):
    """The configured microphone could not deliver a complete stream."""


@dataclass(frozen=True)
class MicrophoneConfig:
    alsa_device: str
    channel: str

    def __post_init__(self) -> None:
        if not isinstance(self.alsa_device, str) or not self.alsa_device.strip():
            raise ValueError("mic.alsa_device 必须是非空 ALSA 设备名")
        if self.channel not in ("left", "right"):
            raise ValueError("mic.channel 必须是 left 或 right")

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG) -> MicrophoneConfig:
        with path.open("rb") as file:
            config = tomllib.load(file)
        mic = config.get("mic")
        if not isinstance(mic, dict):
            raise ValueError("麦克风配置缺少 [mic] 段")
        return cls(mic.get("alsa_device"), mic.get("channel"))


def _pcm_frames(
    capture: subprocess.Popen[bytes], channel_index: int
) -> Iterator[bytes]:
    stdout = capture.stdout
    assert stdout is not None

    frame_number = 0
    while True:
        raw = stdout.read(INPUT_FRAME_BYTES)
        if len(raw) != INPUT_FRAME_BYTES:
            try:
                status = capture.wait(timeout=2)
            except subprocess.TimeoutExpired as error:
                raise MicrophoneError("arecord 已关闭音频流，但进程仍在运行") from error
            raise MicrophoneError(
                f"arecord 采集提前结束（退出码 {status}，"
                f"最后一帧收到 {len(raw)}/{INPUT_FRAME_BYTES} 字节）"
            )

        frame_number += 1
        if frame_number <= STARTUP_FRAMES:
            continue

        output = bytearray(OUTPUT_FRAME_BYTES)
        for index, stereo in enumerate(struct.iter_unpack("<ii", raw)):
            # I²S data occupies the high bits of each signed 32-bit slot.
            struct.pack_into("<h", output, index * 2, stereo[channel_index] >> 16)
        yield bytes(output)


@contextmanager
def open_microphone(config: MicrophoneConfig) -> Iterator[Iterator[bytes]]:
    """Yield a frame iterator for use inside the context manager."""
    command = [
        "arecord",
        "--quiet",
        "--fatal-errors",
        f"--device={config.alsa_device}",
        "--file-type=raw",
        "--format=S32_LE",
        "--channels=2",
        f"--rate={SAMPLE_RATE_HZ}",
        f"--period-time={FRAME_MS * 1000}",
        f"--buffer-time={FRAME_MS * 4000}",
        "-",
    ]
    try:
        capture = subprocess.Popen(command, stdout=subprocess.PIPE)
    except FileNotFoundError as error:
        raise MicrophoneError("找不到 arecord，请在树莓派上安装 alsa-utils") from error

    channel_index = 0 if config.channel == "left" else 1
    with capture:
        try:
            yield _pcm_frames(capture, channel_index)
        finally:
            if capture.poll() is None:
                capture.terminate()
                try:
                    capture.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    capture.kill()
                    capture.wait()


def record_wav(config: MicrophoneConfig, output: Path, seconds: int) -> None:
    """Record an exact number of samples into a new WAV file."""
    if seconds <= 0:
        raise ValueError("录音时长必须大于 0 秒")

    file = output.open("xb")
    try:
        with file, wave.open(file, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE_HZ)
            with open_microphone(config) as frames:
                for _ in range(seconds * 1000 // FRAME_MS):
                    wav.writeframesraw(next(frames))
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="录制 INMP441 麦克风测试音频")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--seconds", type=int, default=5, help="录音秒数，默认 5")
    parser.add_argument("--output", type=Path, required=True, help="新 WAV 文件的路径")
    args = parser.parse_args()

    try:
        record_wav(MicrophoneConfig.load(args.config), args.output, args.seconds)
    except KeyboardInterrupt:
        print("录音已中断", file=sys.stderr)
        return 130
    except (OSError, ValueError, MicrophoneError, wave.Error) as error:
        print(f"麦克风录音失败：{error}", file=sys.stderr)
        return 1

    print(f"已保存 {args.seconds} 秒录音：{args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
