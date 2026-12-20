"""True bearings in degrees clockwise from north. No dependency on the display."""
import math
import threading
import time


def fresh(gps):
    return (gps is not None and gps.valid and gps.lat is not None and gps.lon is not None
            and 0 <= time.time() - gps.updated <= 3)


def course(previous, speed, angle, now):
    """Require two consistent moving RMC fixes. GGA must never refresh this age."""
    if not (speed >= 2.5 and math.isfinite(speed) and angle is not None and 0 <= angle < 360):
        return None, None
    current = (angle, now)
    if previous and 0 < now - previous[1] <= 2.5:
        delta = (angle - previous[0] + 180) % 360 - 180
        if abs(delta) <= 25:
            return current, ((previous[0] + delta / 2) % 360, now)
    return current, None


def resolve(gps):
    if not fresh(gps):
        return None, "等待定位"
    now = time.monotonic()
    yaw = gps.fusion.read(now)
    if yaw is not None:
        return yaw, "融合朝向"
    fix = gps.motion
    if fix and 0 <= now - fix[1] <= 2:
        return fix[0], "行进方向"
    return None, "方向未知"


def turn(delta, tolerance):
    if abs(delta) <= tolerance:
        return "up", "直行"
    if abs(delta) > 135:
        return "uturn", "请掉头"
    if delta > 0:
        return "right", "向右转" if delta > 45 else "稍向右转"
    return "left", "向左转" if delta < -45 else "稍向左转"


class Fusion:
    """GNSS course anchors clockwise yaw. A short gyro hold bridges stops."""
    MAX_GAP = 0.2
    MAX_HOLD = 12.0

    def __init__(self):
        self.lock = threading.Lock()
        self.yaw = self.last = self.anchor = self.up = None
        self.bias = 0.0

    def correct(self, angle, now):
        with self.lock:
            if self.up is None or self.last is None or now - self.last > self.MAX_GAP:
                return
            if self._ready(now):
                error = (angle - self.yaw + 180) % 360 - 180
                self.yaw = (self.yaw + 0.35 * error) % 360
            else:
                self.yaw = angle
            self.anchor = now

    def _ready(self, now):
        return (self.yaw is not None and self.up is not None and self.last is not None
                and 0 <= now - self.last <= self.MAX_GAP
                and 0 <= now - self.anchor <= self.MAX_HOLD)

    def read(self, now):
        with self.lock:
            return self.yaw if self._ready(now) else None

    def sample(self, values, now):
        if len(values) < 6 or not all(math.isfinite(x) for x in values[:6]):
            return
        acc, gyro = values[:3], values[3:6]
        norm = math.sqrt(sum(x*x for x in acc))
        with self.lock:
            dt = now - self.last if self.last is not None else 0
            if self.last is not None and not 0 < dt <= self.MAX_GAP:
                self.bias = 0.0
                self.yaw = self.up = None
            self.last = now
            # Use the measured up axis, not the board's Z axis (vertical display).
            if 0.85 <= norm <= 1.15:
                up = [x/norm for x in acc]
                if self.up is not None:
                    alpha = dt / (0.25 + dt)
                    up = [a + alpha*(b-a) for a,b in zip(self.up, up)]
                size = math.sqrt(sum(x*x for x in up))
                self.up = [x/size for x in up]
            if self.up is None:
                return
            rate = sum(x*y for x,y in zip(self.up, gyro))
            if abs(norm-1) < 0.035 and sum(x*x for x in gyro) < 1:
                self.bias += (rate-self.bias) * min(dt/2, 1)
                rate = self.bias
            if self._ready(now):
                # Right-hand positive about up is counterclockwise.
                self.yaw = (self.yaw - (rate-self.bias)*min(dt, now-self.anchor)) % 360


def run_imu(stop, fusion, alerts):
    """One Maix device handle, independent consumers, no cloud dependency."""
    while not stop.is_set():
        try:
            from maix.ext_dev import imu
            sensor = imu.IMU("default", mode=imu.Mode.DUAL, acc_scale=imu.AccScale.ACC_SCALE_8G)
            while not stop.is_set():
                values = sensor.read()
                now = time.monotonic()
                for consumer in (alerts, fusion):
                    if consumer is not None:
                        try:
                            consumer.sample(values, now)
                        except Exception as exc:
                            print("IMU 数据处理失败", type(consumer).__name__, type(exc).__name__, flush=True)
                stop.wait(0.02)
        except Exception as exc:
            print("IMU 不可用，稍后重试", type(exc).__name__, flush=True)
            stop.wait(10)
