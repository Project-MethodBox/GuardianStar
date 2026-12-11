"""Small framed serial messages for the Pi UART0 to CAM2 UART2 link."""

import json
from time import monotonic
from uuid import uuid4

MAX_FRAME = 2048


def encode(data):
    wire = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(wire) > MAX_FRAME:
        raise ValueError("UART 帧超过 2048 字节，大数据应走 IP")
    return wire


def decode(line):
    if not line.endswith(b"\n") or len(line) > MAX_FRAME:
        raise ValueError("不完整的 UART 帧")
    value = json.loads(line)
    if not isinstance(value, dict) or value.get("v") != 1 or not isinstance(value.get("id"), str) or not 1 <= len(value["id"]) <= 100:
        raise ValueError("无效的 UART 帧")
    return value


def process(line, call, sensor):
    item = decode(line)
    try:
        if item["type"] == "call" and item["payload"]["intent"] in ("OBSTACLE_ALERT", "VISUAL_STATUS"):
            call(item["payload"])
        elif item["type"] == "sensor":
            sensor(item["payload"])
        else:
            raise ValueError("无效的 UART 消息类型")
    except (KeyError, TypeError, ValueError):
        return encode({"v": 1, "id": item["id"], "type": "ack", "ok": False})
    return encode({"v": 1, "id": item["id"], "type": "ack", "ok": True})


def serve(config, stop, call, sensor):
    import serial

    while not stop.is_set():
        try:
            with serial.Serial(config["serial_device"], config["baud_rate"], timeout=0.2, write_timeout=0.3) as port:
                while not stop.is_set():
                    line = port.readline(MAX_FRAME + 1)
                    if not line:
                        continue
                    try:
                        ack = process(line, call, sensor)
                    except (ValueError, UnicodeError):
                        continue
                    port.write(ack)
        except OSError as error:
            print(f"CAM UART 稍后重连（{type(error).__name__}）", flush=True)
            stop.wait(2)


def send(port, kind, payload, frame_id=None, timeout=0.6):
    identifier = frame_id or uuid4().hex
    port.write(encode({"v": 1, "id": identifier, "type": kind, "payload": payload}))
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        line = port.readline(MAX_FRAME + 1)
        if not line:
            continue
        try:
            ack = decode(line)
        except (ValueError, UnicodeError):
            continue
        if ack.get("type") == "ack" and ack["id"] == identifier:
            if ack.get("ok") is True:
                return
            raise ValueError("树莓派拒绝了该 UART 消息")
    raise TimeoutError("树莓派 UART 确认超时")
