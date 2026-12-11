"""332D NMEA receiver and Bluetooth standard Heart Rate Service adapter."""

import asyncio
from threading import Lock
from time import monotonic

from .common import coordinates, now_ms


def nmea_fix(sentence):
    if not sentence.startswith("$") or "*" not in sentence:
        return None
    payload, expected = sentence[1:].split("*", 1)
    check = 0
    for char in payload:
        check ^= ord(char)
    if len(expected) != 2 or expected.upper() != f"{check:02X}":
        return None
    parts = payload.split(",")
    try:
        if parts[0].endswith("RMC") and parts[2] == "A":
            lat, ns, lon, ew = parts[3:7]
            heading = float(parts[8]) if parts[8] else None
        elif parts[0].endswith("GGA") and int(parts[6]) > 0:
            lat, ns, lon, ew = parts[2:6]
            heading = None
        else:
            return None
        if ns not in ("N", "S") or ew not in ("E", "W"):
            return None

        def degrees(value):
            number = float(value)
            whole = int(number // 100)
            minutes = number - whole * 100
            if not 0 <= minutes < 60:
                raise ValueError("invalid NMEA minutes")
            return whole + minutes / 60

        fix = coordinates({"lat": degrees(lat) * (-1 if ns == "S" else 1),
                           "lon": degrees(lon) * (-1 if ew == "W" else 1)})
        if heading is not None and 0 <= heading < 360:
            fix["heading_deg"] = heading
        return fix
    except (ValueError, IndexError, OverflowError):
        return None


class Location:
    def __init__(self, max_age=30):
        self.max_age = max_age
        self.fix = None
        self.seen = 0
        self.lock = Lock()

    def update(self, fix):
        with self.lock:
            self.fix = {**coordinates(fix), "timestamp_ms": now_ms()}
            if "heading_deg" in fix:
                self.fix["heading_deg"] = fix["heading_deg"]
                self.fix["heading_source"] = "gnss_course"
            self.seen = monotonic()
            return dict(self.fix)

    def current(self):
        with self.lock:
            return dict(self.fix) if self.fix and monotonic() - self.seen <= self.max_age else None


def serial_gps(config, stop, callback):
    import serial

    while not stop.is_set():
        try:
            with serial.Serial(config["serial_device"], config["baud_rate"], timeout=1) as device:
                while not stop.is_set():
                    line = device.readline(200).decode("ascii", errors="ignore").strip()
                    if fix := nmea_fix(line):
                        callback(fix)
        except OSError as error:
            print(f"GPS 串口暂不可用（{type(error).__name__}）", flush=True)
            stop.wait(3)


def heart_measurement(raw):
    if len(raw) < 2 or raw[0] & 0x01 and len(raw) < 3:
        raise ValueError("不完整的 Heart Rate Measurement")
    if raw[0] & 0x04 and not raw[0] & 0x02:
        return None  # The peripheral says there is no skin contact.
    return int.from_bytes(raw[1:3] if raw[0] & 1 else raw[1:2], "little") or None


async def receive_heart_rate(address, stop, callback):
    from bleak import BleakClient
    from bleak.exc import BleakError

    def incoming(_sender, packet):
        try:
            bpm = heart_measurement(packet)
        except ValueError:
            return
        if bpm is not None:
            callback(bpm)

    while not stop.is_set():
        try:
            async with BleakClient(address, timeout=7) as band:
                await band.start_notify("00002a37-0000-1000-8000-00805f9b34fb", incoming)
                while band.is_connected and not stop.is_set():
                    await asyncio.sleep(0.5)
        except (OSError, BleakError) as error:
            print(f"心率广播暂不可用（{type(error).__name__}）", flush=True)
            await asyncio.sleep(3)

def qmc5883l(config, stop, callback):
    """Expose raw magnetic axes. A heading needs application calibration and tilt handling."""
    import struct
    from smbus2 import SMBus

    address = config["address"]
    while not stop.is_set():
        try:
            with SMBus(config["bus"]) as bus:
                bus.write_byte_data(address, 0x0B, 0x01)
                bus.write_byte_data(address, 0x09, 0x1D)
                while not stop.wait(0.05):
                    status = bus.read_byte_data(address, 0x06)
                    if status & 1:
                        values = bytes(bus.read_i2c_block_data(address, 0x00, 6))
                        if not status & 2:
                            x, y, z = struct.unpack("<hhh", values)
                            callback({"x": x, "y": y, "z": z, "timestamp_ms": now_ms()})
        except OSError as error:
            print(f"QMC5883L 暂不可用（{type(error).__name__}）", flush=True)
            stop.wait(3)
