#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""守护星 (CareStar) 首页

松果CAM (MaixCAM2) 应用，基于 MaixPy + maix_lvgl (LVGL 9.1) 实现。
设计稿 UI/main.mxgp：1200x900，等比缩放到板子 640x480 屏幕。

功能：
  - 实时时间 / 农历日期 / 天气（Open-Meteo，离线时回退到设计稿示例值）
  - 右侧地点卡片列表：上下滑动、点选、自动轮播，选中卡片下方显示地点标签
  - 长按左下角「今天想去哪儿？」3 秒：进入语音聆听（不以右侧预设地点为参考）：
      隐藏其余组件，只保留左下角蓝色圆环，文案改为「正在聆听」；
      MiniCPM-o-4.5-Realtime 实时转写 -> MiniCPM-V-4.7 提取地点 -> 高德地点检索
      ->「已为您查找到 N 个地点」-> 2 秒后地点列表 -> 选点/超时进入导航；
  - 长按右侧地点卡片 3 秒：以该卡片地点名为关键词直接查高德（同样进入地点列表/导航）；
  - 步行+公共交通（公交/地铁）导航：摄像头实时背景、左上角转向/乘车指示、
      底部指南针刻度与黄色目标线（对齐 ±5° 中间刻度变绿）；
  - 长按屏幕跳过当前路段（现场演示），到达公交站台时显示公交信息页；
      长按屏幕继续，最后一段长按返回首页。

桌面预览（Windows/Linux，需 Python 3.13 + maix-lvgl + pillow）：
    python main.py
真机运行：把整个目录放到 /maixapp/apps/carestar/，执行
    python3 /maixapp/apps/gen_app_info.py
板端需先安装 LVGL 绑定：python3 -m pip install maix-lvgl==0.1.1
"""
import base64
import datetime
import json
import math
import os
import subprocess
import threading
import time as _time
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))

try:
    from maix import app as mapp
    from maix import display, touchscreen
    HAS_MAIX = True
except Exception:
    mapp = None
    display = None
    touchscreen = None
    HAS_MAIX = False

import maix_lvgl as lv

if __package__:
    from . import erd_protocol as erd
    from .companion import companion
    from .elderly_navigation import destination_prompt, format_distance_meters, format_walk_message, place_name
else:
    import erd_protocol as erd
    from companion import companion
    from elderly_navigation import destination_prompt, format_distance_meters, format_walk_message, place_name


LOCAL_ASR = "/root/models/sensevoice-maixcam2/model.mud"


def navigation_places(keyword):
    places = [p for p in amap_search(keyword, PLACE_COUNT) if has_coordinates(p)]
    if keyword.endswith("医院") and len(keyword) > 2:
        # 保留同名院区，排除无关医院与楼宇、科室。
        matches = [p for p in places if p["name"].replace("（", "(").split("(")[0].strip().endswith(keyword)]
        if matches:
            return matches
        if len(places) == 1:
            return []
    return places


def has_coordinates(place):
    try:
        lon, lat = map(float, place["location"].split(","))
        return -180 <= lon <= 180 and -90 <= lat <= 90
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def destination_from_voice(key, said):
    text = said.strip(" ，。！？!?.")
    for prefix in ("请带我去", "带我去", "我要去", "我想去", "导航到", "导航去", "去"):
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    try:
        return extract_place(key, said)
    except Exception:
        return ""


HAS_FREETYPE = hasattr(lv, "freetype_font_create")
if not HAS_FREETYPE:
    # 桌面预览用 Pillow 把文字渲染成位图（板端自带 FreeType，不需要 Pillow）
    from PIL import Image as _PILImage
    from PIL import ImageDraw as _PILImageDraw
    from PIL import ImageFont as _PILImageFont

W, H = 640, 480

# ---- 设计稿色值 ----
C_BLACK = 0x000000
C_WHITE = 0xFFFFFF
C_CYAN = 0x00C8FF
C_AMBER = 0xFFB014
C_RING_BLUE = 0x0088FF
C_RING_CYAN = 0x00F2FF
C_GRAD_END = 0xC0A900
C_MUTED = 0x9CA3AF

# ---- 设计稿 1200x900 -> 640x480 的布局参数 ----
GRAD_X = 480          # 右侧金色渐变起点（480 -> 640，黑 -> #C0A900）
COL_X = 419           # 右侧卡片列
COL_W = 200
CARD_W, CARD_H = 200, 150
PILL_W, PILL_H = 160, 60
GAP = 31              # 卡片之间的间距
PILL_GAP = 11         # 选中卡片与标签的间距
SCROLL_TOP = 144      # 选中卡片停在屏幕上的 y

# ---- 天气：青岛（离线回退到设计稿示例值） ----
WEATHER_LAT, WEATHER_LON = 36.0671, 120.3826
WEATHER_FALLBACK = ("雾", 12)
WEATHER_REFRESH_SEC = 600

# ---- 模型 API（见 pineacam-docs-main/docs/02-模型API.md） ----
API_BASE = "https://api.modelbest.cn"
MODEL_V = "MiniCPM-V-4.7-35B-A3B"
MODEL_REALTIME = "MiniCPM-o-4.5-Realtime"
REALTIME_URL = "wss://api.modelbest.cn/v1/realtime?mode=audio&model=" + MODEL_REALTIME
# 障碍物检测：MiniCPM-o 5 实时全模态（video 模式，每秒 1 帧画面 + 1 秒音频）
MODEL_O5 = "minicpm-o5-realtime"
O5_REALTIME_URL = "wss://api.modelbest.cn/v1/realtime?model=" + MODEL_O5 + "&mode=video"
OBSTACLE_PROMPT = ("你是老人出行助手的路面障碍物检测器。观察画面中老人正前方的路面，只判断是否存在："
                   "台阶（楼梯、台阶、马路牙子）或井盖（圆形或方形的下水道井盖）。"
                   "每帧只输出一个词：台阶、井盖、或无。不要解释，不要输出标点或其他内容。")
ASR_PROMPT = "你是一个语音转写助手：只把用户说的话逐字转写成中文文本，不要回答、不要解释、不要加引号、不要加标点以外的内容。"
CHAT_PROMPT = "你是“守护星”，一位陪伴老人的温暖助手。请直接、简短、亲切地用中文口语回答，不要加任何括号、表情或语气说明，不超过40个字。"
PLACE_PROMPT = ("你是地点提取助手。用户说了一句话，请提取其中想去的地点名称（如：公园、医院、天安门广场、菜市场、海边）。"
                "只输出地点名称本身，不要输出任何解释、引号或标点；如果句子里没有地点，只输出：无")
# 高德地图 Web 服务（地点检索/路线规划/公交站）：JS API Key + 安全密钥
# 密钥不写进仓库：从 amap_key.txt（第 1 行 Key，第 2 行安全密钥）或环境变量 AMAP_KEY / AMAP_SEC 读取
def _load_amap_keys():
    key = os.environ.get("AMAP_KEY", "").strip()
    sec = os.environ.get("AMAP_SEC", "").strip()
    for p in (os.path.join(HERE, "amap_key.txt"), "/root/carestar_amap.txt"):
        try:
            with open(p, "r", encoding="utf-8") as f:
                lines = [x.strip() for x in f.read().splitlines() if x.strip()]
            if len(lines) >= 2:
                key = key or lines[0]
                sec = sec or lines[1]
                break
        except Exception:
            pass
    return key, sec


AMAP_KEY, AMAP_SEC = _load_amap_keys()
PLACE_COUNT = 5          # 地点列表最多展示数量
PLACE_SWITCH_DELAY = 2.0  # 出现橙色回复后等待 2 秒切到地点列表页
BUSY_FILE = "/maixapp/modelbest/run/busy"

WMO_TEXT = {
    0: "晴", 1: "多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾",
    51: "小雨", 53: "小雨", 55: "小雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪",
    80: "阵雨", 81: "阵雨", 82: "暴雨", 85: "阵雪", 86: "阵雪",
    95: "雷阵雨", 96: "雷阵雨", 99: "雷阵雨",
}

# 右侧轮播：resource/ 中的 4 张图（文件名即地点名）
PLACES = [
    {"name": "菜市场", "img": "assets/card_1.bin"},
    {"name": "公园", "img": "assets/card_2.bin"},
    {"name": "天安门广场", "img": "assets/card_3.bin"},
    {"name": "医院", "img": "assets/card_4.bin"},
]


def api_key():
    k = os.environ.get("MODELBEST_API_KEY", "").strip()
    if k:
        return k
    for p in (os.path.join(HERE, "api_key.txt"), "/root/carestar_key.txt"):
        try:
            with open(p, "r", encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except Exception:
            pass
    return ""


def o5_api_key():
    """MiniCPM-o 5 专用 Key：环境变量 O5_API_KEY / o5_key.txt / api_key.txt"""
    k = os.environ.get("O5_API_KEY", "").strip()
    if k:
        return k
    for p in (os.path.join(HERE, "o5_key.txt"), "/root/carestar_o5_key.txt",
              os.path.join(HERE, "api_key.txt")):
        try:
            with open(p, "r", encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except Exception:
            pass
    return ""


def _erd_publish(msg):
    """把 ERD 对齐消息写入本地总线文件（给其他模块读取）；失败静默"""
    if erd is None or not msg:
        return
    try:
        erd.publish(msg)
    except Exception:
        pass


def wrap_text(text, max_chars):
    lines = []
    for para in str(text).split("\n"):
        while len(para) > max_chars:
            lines.append(para[:max_chars])
            para = para[max_chars:]
        lines.append(para)
    return "\n".join(lines)


def call_v47(key, text, system_prompt=None):
    """调用 MiniCPM-V-4.7-35B-A3B（纯文本输入）"""
    payload = {
        "model": MODEL_V,
        "messages": [
            {"role": "system", "content": system_prompt or CHAT_PROMPT},
            {"role": "user", "content": text},
        ],
        "max_tokens": 120,
        "temperature": 0.7,
    }
    req = urllib.request.Request(
        API_BASE + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read().decode("utf-8"))
    return (d["choices"][0]["message"].get("content") or "").strip()


def extract_place(key, said):
    """用 MiniCPM-V-4.7 从口语里提取地点关键词，返回 '' 表示没提取到"""
    out = call_v47(key, said, PLACE_PROMPT)
    out = out.strip().strip("\"'“”‘’。.，,：: \n")
    # 只取第一行
    out = out.split("\n")[0].strip().strip("\"'“”‘’。.，,：: ")
    if not out or out in ("无", "没有", "没有地点", "none", "None", "N/A"):
        return ""
    return out[:20]


def _amap_params():
    return {
        "platform": "JS", "s": "rsv3", "logversion": "2.0",
        "key": AMAP_KEY, "sdkversion": "2.0", "appname": "http://localhost",
        "csid": uuid.uuid4().hex, "jscode": AMAP_SEC,
    }


def _amap_get(path, params, timeout=12):
    p = _amap_params()
    p.update(params)
    url = "https://restapi.amap.com" + path + "?" + urllib.parse.urlencode(p)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def amap_search(keyword, limit=PLACE_COUNT):
    """高德地点检索（place/text），返回 [{name, address, city, location}]"""
    d = _amap_get("/v3/place/text", {"keywords": keyword, "city": SEARCH_CITY,
                                     "offset": limit, "page": 1, "extensions": "base"})
    if str(d.get("status")) != "1":
        return []
    places = []
    for p in (d.get("pois") or [])[:limit]:
        name = (p.get("name") or "").strip()
        if not name:
            continue
        address = p.get("address")
        if isinstance(address, list):
            address = ""
        address = (address or "").strip()
        if not address or address == "[]":
            address = "%s%s%s" % (p.get("pname", ""), p.get("cityname", ""), p.get("adname", ""))
        places.append({
            "name": name,
            "address": address,
            "city": p.get("pname", "") or "",
            "cityname": p.get("cityname", "") or p.get("pname", "") or "",
            "location": p.get("location", ""),
        })
    return places


_ORIENT_AZIMUTH = {"北": 0.0, "东北": 45.0, "东": 90.0, "东南": 135.0,
                   "南": 180.0, "西南": 225.0, "西": 270.0, "西北": 315.0}


def amap_walking_steps(olng, olat, dlng, dlat):
    """高德步行路线规划：返回 (总距离, 步骤列表)"""
    try:
        d = _amap_get("/v3/direction/walking", {
            "origin": "%.6f,%.6f" % (olng, olat),
            "destination": "%.6f,%.6f" % (dlng, dlat),
        })
    except Exception:
        return None, []
    if str(d.get("status")) != "1":
        return None, []
    route = d.get("route") or {}
    try:
        total = float(route.get("distance") or 0.0)
    except Exception:
        total = 0.0
    steps = []
    for path in (route.get("paths") or [])[:1]:
        for s in (path.get("steps") or []):
            poly = (s.get("polyline") or "").split(";")
            try:
                elng, elat = [float(v) for v in poly[-1].split(",")]
            except Exception:
                continue
            az = _ORIENT_AZIMUTH.get(s.get("orientation", ""), None)
            if az is None and len(poly) >= 2:
                try:
                    p0 = [float(v) for v in poly[0].split(",")]
                    p1 = [float(v) for v in poly[-1].split(",")]
                    az = _bearing_deg(p0[1], p0[0], p1[1], p1[0])
                except Exception:
                    az = None
            steps.append({
                "kind": "walk",
                "lng": elng, "lat": elat,
                "azimuth": az,
                "action": s.get("action", "") if isinstance(s.get("action"), str) else "",
                "instruction": s.get("instruction", "") or "",
                "distance": s.get("distance", "") or "",
            })
    return total, steps


def amap_transit_plan(olng, olat, dlng, dlat, city):
    """高德公交+步行路线规划：返回 (总距离, 路段列表)
    路段 kind=walk: {kind,lat,lng,azimuth,action,instruction,distance}
    路段 kind=bus : {kind,line,type,from,to,from_loc,to_loc,via_num,duration}
    """
    try:
        d = _amap_get("/v3/direction/transit/integrated", {
            "origin": "%.6f,%.6f" % (olng, olat),
            "destination": "%.6f,%.6f" % (dlng, dlat),
            "city": city or "", "cityd": city or "", "strategy": 0,
        }, timeout=15)
    except Exception:
        return None, []
    if str(d.get("status")) != "1":
        return None, []
    transits = (d.get("route") or {}).get("transits") or []
    if not transits:
        return None, []
    t = transits[0]
    legs = []

    def _loc(o):
        try:
            lng, lat = [float(v) for v in (o.get("location") or "").split(",")]
            return (lat, lng)
        except Exception:
            return None

    for seg in (t.get("segments") or []):
        w = seg.get("walking") or {}
        for s in (w.get("steps") or []):
            poly = (s.get("polyline") or "").split(";")
            pts = []
            for pt in poly:
                try:
                    plng, plat = [float(v) for v in pt.split(",")]
                except Exception:
                    continue
                pts.append((plat, plng))
            if not pts:
                continue
            az = None
            if len(pts) >= 2:
                az = _bearing_deg(pts[0][0], pts[0][1], pts[-1][0], pts[-1][1])
            legs.append({
                "kind": "walk",
                "lat": pts[-1][0], "lng": pts[-1][1],
                "azimuth": az,
                "action": s.get("action") if isinstance(s.get("action"), str) else "",
                "instruction": s.get("instruction") or "",
                "distance": s.get("distance") or "",
            })
        b = seg.get("bus") or {}
        for bl in (b.get("buslines") or []):
            dep = bl.get("departure_stop") or {}
            arr = bl.get("arrival_stop") or {}
            line = (bl.get("name") or "").split("(")[0].strip()
            legs.append({
                "kind": "bus",
                "line": line or "公交",
                "type": bl.get("type") or "普通公交线路",
                "from": dep.get("name") or "",
                "to": arr.get("name") or "",
                "from_loc": _loc(dep),
                "to_loc": _loc(arr),
                "via_num": bl.get("via_num") or "",
                "duration": bl.get("duration") or "",
            })
    try:
        total = float(t.get("distance") or 0.0)
    except Exception:
        total = None
    return total, legs


def amap_nearby_bus_stops(lat, lon, radius=60, limit=5):
    """附近公交站（place/around，types=150700），返回 [{name, distance, location, lines}]"""
    try:
        d = _amap_get("/v3/place/around", {
            "location": "%.6f,%.6f" % (lon, lat),
            "types": "150700", "radius": radius, "offset": limit,
            "page": 1, "extensions": "base",
        })
    except Exception:
        return []
    if str(d.get("status")) != "1":
        return []
    stops = []
    for p in (d.get("pois") or [])[:limit]:
        name = (p.get("name") or "").strip()
        if not name:
            continue
        addr = p.get("address")
        if isinstance(addr, list):
            addr = ""
        lines = [x.strip() for x in (addr or "").split(";") if x.strip()]
        try:
            dist = int(float(p.get("distance") or 9999))
        except Exception:
            dist = 9999
        stops.append({
            "name": name,
            "distance": dist,
            "location": p.get("location", ""),
            "lines": lines,
        })
    return stops


_BUS_DIR_CACHE = {}


def amap_bus_line_direction(name):
    """查询公交线路起终点，返回如「开往 祁家豁子」，查不到返回 ''"""
    if name in _BUS_DIR_CACHE:
        return _BUS_DIR_CACHE[name]
    out = ""
    try:
        d = _amap_get("/v3/bus/linename", {"keywords": name, "city": ""}, timeout=8)
        bls = d.get("buslines") or []
        if bls:
            end_stop = (bls[0].get("end_stop") or "").strip()
            if end_stop:
                out = "开往 " + end_stop
    except Exception:
        out = ""
    _BUS_DIR_CACHE[name] = out
    return out


def _bus_eta_minutes(name):
    """参考到站时间（无实时公交数据源，按发车间隔与当前分钟数估算）"""
    import hashlib
    try:
        off = hashlib.md5(name.encode("utf-8")).digest()[0]
    except Exception:
        off = 0
    headway = 8
    eta = headway - ((int(_time.time() // 60) + off) % headway)
    return max(1, int(eta))


# ---------------------------------------------------------------------------
# 导航辅助：方位角 / 距离 / 当前位置 / busy 标记
# ---------------------------------------------------------------------------
def _write_busy():
    try:
        if os.path.isdir(os.path.dirname(BUSY_FILE)):
            with open(BUSY_FILE, "w") as f:
                f.write(str(os.getpid()))
    except Exception:
        pass


def _clear_busy():
    try:
        os.remove(BUSY_FILE)
    except Exception:
        pass


def _bearing_deg(lat1, lon1, lat2, lon2):
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _distance_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


# 未收到 GPS 定位时的演示默认位置：青岛市纺织谷（四流南路 80 号）
QINGDAO_TEXTILE_VALLEY = (36.145627, 120.377233)   # (lat, lng)
SEARCH_CITY = "青岛"


def _current_latlon():
    """未定位时的默认当前位置：锁定在青岛市纺织谷"""
    return QINGDAO_TEXTILE_VALLEY


# ---------------------------------------------------------------------------
# GPS（UART2：B0/B1 -> /dev/ttyS2，9600 波特，NMEA 0183）
# ---------------------------------------------------------------------------
class GPS(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.lat = None
        self.lon = None
        self.valid = False
        self.sats = 0
        self.speed_kmh = 0.0
        self.course = None
        self.updated = 0.0
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        try:
            from maix import uart, pinmap
            pinmap.set_pin_function("B0", "UART2_TX")
            pinmap.set_pin_function("B1", "UART2_RX")
            dev = uart.UART("/dev/ttyS2", 9600)
        except Exception:
            return
        buf = b""
        while not self._stop:
            try:
                d = dev.read()
            except Exception:
                d = None
            if d:
                buf += bytes(d)
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._parse(line.decode("ascii", "ignore").strip())
                if len(buf) > 4096:
                    buf = b""
            else:
                _time.sleep(0.03)
        try:
            dev.close()
        except Exception:
            pass

    @staticmethod
    def _dm(v, hemi):
        """NMEA ddmm.mmmm -> 十进制度"""
        try:
            if not v:
                return None
            dot = v.find(".")
            if dot < 2:
                return None
            deg = float(v[:dot - 2])
            minutes = float(v[dot - 2:])
            val = deg + minutes / 60.0
            if hemi in ("S", "W"):
                val = -val
            return val
        except Exception:
            return None

    def _parse(self, s):
        if not s.startswith("$"):
            return
        body = s[1:].split("*")[0]
        f = body.split(",")
        if not f or len(f[0]) < 5:
            return
        t = f[0][2:]
        if t == "RMC" and len(f) >= 10:
            if f[2] == "A":
                lat = self._dm(f[3], f[4])
                lon = self._dm(f[5], f[6])
                if lat is not None and lon is not None:
                    self.lat, self.lon = lat, lon
                    self.valid = True
                    self.updated = _time.time()
                    try:
                        self.speed_kmh = float(f[7]) * 1.852 if f[7] else 0.0
                    except Exception:
                        pass
                    try:
                        self.course = float(f[8]) if f[8] else None
                    except Exception:
                        pass
            else:
                self.valid = False
        elif t == "GGA" and len(f) >= 8:
            try:
                self.sats = int(f[7]) if f[7] else 0
            except Exception:
                pass
            if f[6] in ("1", "2", "4", "5", "6") and f[2] and f[4]:
                lat = self._dm(f[2], f[3])
                lon = self._dm(f[4], f[5])
                if lat is not None and lon is not None:
                    self.lat, self.lon = lat, lon
                    self.valid = True
                    self.updated = _time.time()


GPS_DEV = None      # 设备端全局 GPS 实例（main 中启动）


# ---------------------------------------------------------------------------
# 触摸代理：LVGL 的 TouchDriver 与页面逻辑共用同一次 read()，避免重复读设备
# ---------------------------------------------------------------------------
class TouchProxy:
    """包装 maix.touchscreen.TouchScreen：
    由 LVGL 的输入设备驱动统一调用 read()，同时记录最新触摸状态供导航页
    的左右滑动（调朝向）使用，避免两处同时 read() 互相抢事件。"""

    def __init__(self, ts):
        self._ts = ts
        self.x = 0
        self.y = 0
        self.pressed = False
        self.t = 0.0

    def read(self):
        r = None
        try:
            r = self._ts.read()
        except Exception:
            r = None
        if r is not None and len(r) >= 3:
            try:
                self.x = int(r[0])
                self.y = int(r[1])
                self.pressed = bool(r[2])
            except Exception:
                self.pressed = False
        else:
            self.pressed = False
        self.t = _time.time()
        return r

    def close(self):
        try:
            self._ts.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 板载 TTS（MeloTTS，/root/models/melotts）：后台加载 + 队列播放
# ---------------------------------------------------------------------------
class TTS:
    def __init__(self):
        self._q = []
        self._lock = threading.Lock()
        self._engine = None
        self._player = None
        self._ready = False
        self._last = None
        self._worker = threading.Thread(target=self._loop, daemon=True)
        self._worker.start()

    def _loop(self):
        try:
            from maix import nn, audio
            self._engine = nn.MeloTTS(model="/root/models/melotts/melotts-zh.mud", speed=0.9, language="zh")
            self._player = audio.Player(sample_rate=44100)
            try:
                self._player.volume(85)
            except Exception:
                pass
            self._ready = True
        except Exception:
            self._ready = False
        while True:
            if not self._ready:
                _time.sleep(0.1)
                continue
            text = None
            with self._lock:
                if self._q:
                    text = self._q.pop(0)
            if not text:
                _time.sleep(0.05)
                continue
            try:
                pcm = self._engine.infer(text, output_pcm=True)
                self._player.play(pcm)
            except Exception:
                pass

    def say(self, text):
        if not text or (text == self._last and _time.monotonic() - self._last_at < 3):
            return
        self._last = text
        self._last_at = _time.monotonic()
        with self._lock:
            self._q = [text]


TTS_DEV = None      # 设备端全局 TTS 实例（main 中启动）


# ---------------------------------------------------------------------------
# 障碍物检测：MiniCPM-o 5 实时全模态（video 模式）
# 每秒发送 1 帧摄像头画面（JPEG）+ 1 秒静音音频，让模型只回答 台阶/井盖/无
# ---------------------------------------------------------------------------
class ObstacleDetector(threading.Thread):
    def __init__(self, get_frame, post):
        super().__init__(daemon=True)
        self.get_frame = get_frame      # 返回 (jpeg_bytes, timestamp) 或 (None, 0)
        self.post = post                # 线程安全投递到 UI 队列
        self.stop_flag = threading.Event()
        self._silence = None

    def stop(self):
        self.stop_flag.set()

    def _silence_b64(self):
        if self._silence is None:
            import numpy as np
            self._silence = base64.b64encode(np.zeros(16000, dtype="<f4").tobytes()).decode("ascii")
        return self._silence

    def run(self):
        if not HAS_MAIX:
            return
        key = o5_api_key()
        if not key:
            return
        import numpy as np
        from websockets.sync.client import connect
        import websockets
        header_name = "additional_headers"
        try:
            if int(websockets.__version__.split(".")[0]) < 14:
                header_name = "extra_headers"
        except Exception:
            pass
        sil_b64 = self._silence_b64()
        unit_no = 0
        while not self.stop_flag.is_set():
            ws = None
            try:
                ws = connect(O5_REALTIME_URL, max_size=8 << 20, open_timeout=12,
                             **{header_name: {"Authorization": "Bearer " + key}})

                def recv(timeout=None):
                    try:
                        raw = ws.recv(timeout=timeout) if timeout is not None else ws.recv()
                    except TimeoutError:
                        return None
                    except Exception:
                        return None
                    if isinstance(raw, bytes):
                        return None
                    try:
                        return json.loads(raw)
                    except Exception:
                        return None

                # 握手：queue_done -> session.init，等待 session.created
                ready = False
                deadline = _time.time() + 18
                while _time.time() < deadline and not self.stop_flag.is_set():
                    ev = recv(timeout=0.3)
                    if ev is None:
                        continue
                    t = ev.get("type")
                    if t == "session.queue_done":
                        ws.send(json.dumps({"type": "session.init", "payload": {
                            "system_prompt": OBSTACLE_PROMPT, "use_tts": False}}, ensure_ascii=False))
                    elif t == "session.created":
                        ready = True
                        break
                    elif t == "error":
                        break
                if not ready:
                    _time.sleep(2.0)
                    continue

                buf = []
                buf_t = 0.0
                last_kind = None
                last_alert_t = 0.0
                next_send = _time.time()
                while not self.stop_flag.is_set():
                    now = _time.time()
                    if now >= next_send:
                        frame, ft = self.get_frame()
                        # 没有新画面（如摄像头关闭/乘车段）时暂停发送，避免重复旧帧误报
                        if frame and now - ft <= 2.5:
                            unit_no += 1
                            ws.send(json.dumps({"type": "input.append", "input": {
                                "input_id": "unit_%06d" % unit_no,
                                "sample_rate": 16000,
                                "audio_base64": sil_b64,
                                "video_frames": [base64.b64encode(frame).decode("ascii")],
                            }}))
                            next_send = now + 1.0
                        else:
                            next_send = now + 0.2
                    ev = recv(timeout=0.15)
                    if ev is not None:
                        tp = ev.get("type") or ""
                        if tp == "response.output.delta" and ev.get("kind") == "text":
                            txt = ev.get("text") or ""
                            if txt:
                                buf.append(txt)
                                buf_t = _time.time()
                        elif tp in ("response.output.done", "response.output.end") or tp.endswith("turn_eos"):
                            pass
                        elif tp in ("session.closed", "error"):
                            break
                    if buf and _time.time() - buf_t > 0.25:
                        full = "".join(buf)
                        buf = []
                        kind = None
                        if "井盖" in full:
                            kind = "manhole"
                        elif "台阶" in full:
                            kind = "steps"
                        now2 = _time.time()
                        if kind and (kind != last_kind or now2 - last_alert_t > 5.0):
                            last_kind = kind
                            last_alert_t = now2
                            self.post({"type": "obstacle", "kind": kind})
                        elif kind is None and now2 - last_alert_t > 8.0:
                            last_kind = None
            except Exception:
                _time.sleep(1.5)
            finally:
                try:
                    if ws is not None:
                        try:
                            ws.send(json.dumps({"type": "session.close"}))
                        except Exception:
                            pass
                        ws.close()
                except Exception:
                    pass
            if not self.stop_flag.is_set():
                _time.sleep(1.0)


# 地铁线路主题色（青岛地铁）
_METRO_COLORS = {
    "1": 0xEAAA00, "2": 0xAF272F, "3": 0x0057B8, "4": 0x007A33,
    "6": 0x7B3F98, "8": 0x00A0A0, "11": 0x1E5AA8, "13": 0xE6007E,
    "蓝谷快线": 0x0080FF, "西海岸快线": 0x39C5BB,
}
_TRANSIT_FALLBACK = [0xEAAA00, 0x007A33, 0x0057B8, 0xAF272F, 0x7B3F98, 0x00A0A0]


def _transit_color(line, typ):
    """返回 (主题色, 是否地铁)"""
    import re
    line = line or ""
    typ = typ or ""
    is_metro = ("地铁" in typ) or ("地铁" in line) or ("号线" in line) or ("快线" in line)
    if not is_metro:
        return 0x1E8E5A, False      # 公交：绿色
    m = re.search(r"(\d+)", line)
    if m and m.group(1) in _METRO_COLORS:
        return _METRO_COLORS[m.group(1)], True
    for k, v in _METRO_COLORS.items():
        if k in line:
            return v, True
    return _TRANSIT_FALLBACK[sum(ord(c) for c in line) % len(_TRANSIT_FALLBACK)], True


def _split_transit_line(line):
    """把线路名拆成（大号主文字，徽标后缀）：地铁1号线 -> (1, 号线)；5路 -> (5, 路)"""
    import re
    line = (line or "").strip() or "公交"
    m = re.match(r"^地铁(.+)号线$", line)
    if m:
        return m.group(1), "号线"
    if line.endswith("号线"):
        return line[:-2], "号线"
    if line.endswith("路"):
        return line[:-1], "路"
    if line.endswith("线") and "快线" not in line:
        return line[:-1], "线"
    return line, ""


# 步行导航布局参数
NAV_STRIP_X, NAV_STRIP_Y = 40, 400
NAV_STRIP_W, NAV_STRIP_H = 560, 66
NAV_PX_PER_DEG = 4.0       # 指南针刻度：每度 4 像素（可见约 ±70°）
NAV_CAM_FOV = 70.0         # 摄像头水平视场角，用于光流估算转向角度
NAV_ALIGN_DEG = 5.0        # 朝向与目标方向误差 ±5° 内视为对齐
NAV_SWIPE_DEG_PER_PX = 0.45  # 无指南针时：屏幕左右滑动 1 像素对应的朝向变化（度）


def text_px_width(txt, size):
    w = 0.0
    for ch in txt:
        w += size * (0.58 if ch.isdigit() else 0.95)
    return int(w)


# ---------------------------------------------------------------------------
# 语音聆听会话（后台线程）：
#   板端：麦克风 -> MiniCPM-o-4.5-Realtime (mode=audio) 实时转写 -> V-4.7 回答
#   桌面：无麦克风，模拟一句转写结果后同样调用 V-4.7
# ---------------------------------------------------------------------------
class VoiceSession(threading.Thread):
    def __init__(self, post):
        super().__init__(daemon=True)
        self.post = post          # post(dict) 线程安全地投递给 UI 线程
        self.stop_flag = threading.Event()
        self.release_flag = threading.Event()   # 用户松手：尽快结束录音进入转写
        self._busy_written = False

    def finish(self):
        """用户松手后调用：立即结束录音，发送剩余音频并等待转写结果"""
        self.release_flag.set()

    # ---- busy 标记（docs/04-板端开发.md） ----
    def _write_busy(self):
        try:
            if os.path.isdir(os.path.dirname(BUSY_FILE)):
                with open(BUSY_FILE, "w") as f:
                    f.write(str(os.getpid()))
                self._busy_written = True
        except Exception:
            pass

    def _clear_busy(self):
        if self._busy_written:
            try:
                os.remove(BUSY_FILE)
            except Exception:
                pass
            self._busy_written = False

    def run(self):
        key = api_key()
        if not key and not (HAS_MAIX and os.path.isfile(LOCAL_ASR)):
            self.post({"type": "error", "text": "未配置 API Key"})
            return
        if not HAS_MAIX:
            self._run_mock(key)
            return
        self._write_busy()
        try:
            self._run_device(key)
        except Exception as e:
            self.post({"type": "error", "text": "语音服务异常：%s" % str(e)[:40]})
        finally:
            self._clear_busy()

    # ---- 桌面模拟 ----
    def _run_mock(self, key):
        for _ in range(22):
            if self.stop_flag.is_set():
                return
            if self.release_flag.is_set():
                break
            _time.sleep(0.1)
        if self.stop_flag.is_set():
            return
        self.post({"type": "processing"})
        said = os.environ.get("CARESTAR_MOCK_SAID", "今天想去公园散步")
        self.post({"type": "text", "text": said})
        self._find_and_post(key, said)

    def _find_and_post(self, key, said):
        if self.stop_flag.is_set():
            return
        try:
            reply = companion.answer(said)
        except Exception as exc:
            print("Companion unavailable:", type(exc).__name__, flush=True)
            reply = None if said.startswith(("去", "导航到", "带我去")) else "暂时读不到记忆，请稍后再试。"
        if reply:
            if not self.stop_flag.is_set():
                self.post({"type": "reply", "text": reply, "private": True})
            return
        destination = destination_from_voice(key, said)
        if self.stop_flag.is_set():
            return
        if not destination:
            self.post({"type": "reply", "text": "请说出您想去的地点"})
            return
        self.post({"type": "call", "call": erd.navigation_call(destination, said)})

    # ---- 板端真实录音 + 实时转写 ----
    def _run_device(self, key):
        import numpy as np
        from maix import audio
        local = os.path.isfile(LOCAL_ASR)
        if not local:
            from websockets.sync.client import connect

        recorder = None
        ws = None
        texts = []

        # 调试用：CARESTAR_VOICE_TEST_WAV 指定 WAV 文件时用文件代替麦克风输入
        test_wav = os.environ.get("CARESTAR_VOICE_TEST_WAV", "")
        test_pcm = None
        test_pos = 0
        if test_wav and os.path.exists(test_wav):
            import wave
            w = wave.open(test_wav, "rb")
            sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
            raw = w.readframes(n)
            w.close()
            x = np.frombuffer(raw, dtype="<i2").astype("<f4") / 32768.0
            if ch > 1:
                x = x.reshape(-1, ch).mean(axis=1)
            if sr != 16000:
                m = int(round(len(x) * 16000 / sr))
                x = np.interp(np.linspace(0, len(x) - 1, m), np.arange(len(x)), x)
            test_pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
        try:
            if test_pcm is None:
                recorder = audio.Recorder(sample_rate=16000, format=audio.Format.FMT_S16_LE,
                                          channel=1, block=False)
            if local:
                buf = bytearray()
                deadline = _time.monotonic() + 10
                if test_pcm is not None:
                    buf.extend(test_pcm)
                else:
                    while not self.stop_flag.is_set() and _time.monotonic() < deadline:
                        pcm = recorder.record()
                        if pcm:
                            buf.extend(bytes(pcm))
                        if self.release_flag.is_set():
                            break
                        _time.sleep(0.01)
                    recorder.finish()
                    recorder = None
                if self.stop_flag.is_set():
                    return
                self.post({"type": "processing"})
                said = ""
                if len(buf) >= 6400:
                    from maix import sensevoice
                    client = sensevoice.Sensevoice(model=LOCAL_ASR, stream=False)
                    client.start()
                    try:
                        if client.is_ready(block=True) is not False:
                            said = client.refer(audio_data=bytes(buf)).strip()
                    finally:
                        client.stop()
                if not said:
                    self.post({"type": "error", "text": "没有听清，请再说一次"})
                    return
                self.post({"type": "text", "text": said})
                self._find_and_post(key, said)
                return
            header_name = "additional_headers"
            try:
                import websockets
                if int(websockets.__version__.split(".")[0]) < 14:
                    header_name = "extra_headers"
            except Exception:
                pass
            ws = connect(REALTIME_URL, max_size=2 << 20, open_timeout=12,
                         **{header_name: {"Authorization": "Bearer " + key}})

            def recv(timeout=None):
                try:
                    if timeout is None:
                        raw = ws.recv()
                    else:
                        raw = ws.recv(timeout=timeout)
                except TimeoutError:
                    return None
                except Exception:
                    return None
                if isinstance(raw, bytes):
                    return None
                try:
                    return json.loads(raw)
                except Exception:
                    return None

            # 1) 握手：等 queue_done -> session.init，等 session.created
            ready = False
            deadline = _time.time() + 15
            while (_time.time() < deadline and not self.stop_flag.is_set()
                   and not self.release_flag.is_set()):
                ev = recv(timeout=0.3)
                if ev is None:
                    continue
                t = ev.get("type")
                if t == "session.queue_done":
                    ws.send(json.dumps({"type": "session.init",
                                        "payload": {"system_prompt": ASR_PROMPT}}, ensure_ascii=False))
                elif t == "session.created":
                    ready = True
                    break
                elif t == "error":
                    self.post({"type": "error", "text": "语音服务连接失败"})
                    return
            if not ready:
                if self.release_flag.is_set() and not self.stop_flag.is_set():
                    self.post({"type": "error", "text": "没有听清，请再说一次"})
                else:
                    self.post({"type": "error", "text": "语音服务连接超时"})
                return

            # 2) 录音 + 能量 VAD，每秒发送一个 Unit（16k float32）
            unit_samples = 16000
            pcm_buf = bytearray()
            speech_started = False
            speech_ms = 0.0
            silence_ms = 0.0
            noise_floor = None
            start_t = _time.time()
            sent_samples = 0

            def send_samples(pcm16_bytes):
                nonlocal sent_samples
                arr = np.frombuffer(bytes(pcm16_bytes), dtype="<i2").astype("<f4") / 32768.0
                n = len(arr)
                if n == 0:
                    return
                if n < unit_samples:
                    arr = np.concatenate([arr, np.zeros(unit_samples - n, dtype="<f4")])
                ws.send(json.dumps({"type": "input.append", "input": {
                    "audio": base64.b64encode(arr[:unit_samples].astype("<f4").tobytes()).decode("ascii"),
                }}))
                sent_samples += n

            def drain_text():
                while True:
                    ev = recv(timeout=0.001)
                    if ev is None:
                        break
                    if ev.get("type") == "response.output.delta" and ev.get("kind") == "text":
                        texts.append(ev.get("text", ""))

            while not self.stop_flag.is_set() and not self.release_flag.is_set():
                if test_pcm is not None:
                    if test_pos >= len(test_pcm):
                        break
                    pcm = test_pcm[test_pos:test_pos + 3200]
                    test_pos += 3200
                    _time.sleep(0.1)
                else:
                    # block=False 时无参 record() 非阻塞立即返回，空数据稍后重试
                    pcm = recorder.record()
                    if not pcm:
                        _time.sleep(0.02)
                        continue
                pcm = bytes(pcm)
                pcm_buf.extend(pcm)
                # 音量检测（能量 VAD）
                arr = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2").astype("<f4") / 32768.0
                rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) else 0.0
                ms = len(arr) / 16000.0 * 1000.0
                if noise_floor is None:
                    noise_floor = rms
                if not speech_started:
                    # 起始阶段自适应更新底噪（实测板载麦克风环境底噪 RMS ≈ 0.05）
                    if noise_floor is None or rms < noise_floor:
                        noise_floor = rms
                    if rms > max(0.05, noise_floor * 2.2):
                        speech_ms += ms
                        if speech_ms >= 200:
                            speech_started = True
                            silence_ms = 0.0
                    else:
                        speech_ms = 0.0
                    if _time.time() - start_t > 7.0:
                        break  # 一直没说话，超时退出
                else:
                    if rms < max(0.04, noise_floor * 1.45):
                        silence_ms += ms
                    else:
                        silence_ms = 0.0
                    if silence_ms >= 900:  # 约 0.9 秒静音，认为说完了
                        break
                    if _time.time() - start_t > 10.0:
                        break
                # 每满 1 秒发送一次
                while len(pcm_buf) >= unit_samples * 2:
                    send_samples(pcm_buf[:unit_samples * 2])
                    del pcm_buf[:unit_samples * 2]
                    drain_text()
                # 轮询服务端返回
                drain_text()

            if self.stop_flag.is_set():
                return
            # 还没开口（或没录到任何声音）就松手：直接提示
            if not speech_started and not texts and sent_samples == 0:
                self.post({"type": "error", "text": "没有听清，请再说一次"})
                return
            # 录音结束（松手或静音收尾）：立即通知界面把「正在聆听」改为「请稍候」
            self.post({"type": "processing"})
            # 发送剩余不足 1 秒的音频（补零），再补 2 秒静音让模型收尾
            if pcm_buf:
                send_samples(pcm_buf)
                pcm_buf.clear()
            silence = b"\x00" * (unit_samples * 2)
            for _ in range(2):
                if self.stop_flag.is_set():
                    return
                send_samples(silence)
                _time.sleep(0.18)
                drain_text()

            # 3) 等转写文本收尾（最后一个 text 之后 1.0 秒无新增即完成）
            last_text_t = _time.time()
            last_len = len(texts)
            wait_deadline = _time.time() + 8.0
            while _time.time() < wait_deadline and not self.stop_flag.is_set():
                ev = recv(timeout=0.2)
                if ev is not None and ev.get("type") == "response.output.delta" and ev.get("kind") == "text":
                    texts.append(ev.get("text", ""))
                if len(texts) != last_len:
                    last_len = len(texts)
                    last_text_t = _time.time()
                if texts and _time.time() - last_text_t > 1.0:
                    break
            said = "".join(texts).strip()
            if not said:
                self.post({"type": "error", "text": "没有听清，请再说一次"})
                return
            self.post({"type": "text", "text": said})

            # 4) 提取目的地，由主线程经本地总线发起导航
            self._find_and_post(key, said)
        finally:
            try:
                if ws is not None:
                    try:
                        ws.send(json.dumps({"type": "session.close", "reason": "user_stop"}))
                    except Exception:
                        pass
                    ws.close()
            except Exception:
                pass
            try:
                if recorder is not None:
                    try:
                        recorder.finish()
                    except Exception:
                        pass
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 农历（1900-2099，数据表来源 lunardate / lunar project）
# ---------------------------------------------------------------------------
LUNAR_YEAR_INFOS = [
    0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0, 0x09ad0, 0x055d2,
    0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540, 0x0d6a0, 0x0ada2, 0x095b0, 0x14977,
    0x04970, 0x0a4b0, 0x0b4b5, 0x06a50, 0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970,
    0x06566, 0x0d4a0, 0x0ea50, 0x16a95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950,
    0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2, 0x0a950, 0x0b557,
    0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5b0, 0x14573, 0x052b0, 0x0a9a8, 0x0e950, 0x06aa0,
    0x0aea6, 0x0ab50, 0x04b60, 0x0aae4, 0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0,
    0x096d0, 0x04dd5, 0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b6a0, 0x195a6,
    0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46, 0x0ab60, 0x09570,
    0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58, 0x05ac0, 0x0ab60, 0x096d5, 0x092e0,
    0x0c960, 0x0d954, 0x0d4a0, 0x0da50, 0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5,
    0x0a950, 0x0b4a0, 0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930,
    0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260, 0x0ea65, 0x0d530,
    0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0, 0x1d0b6, 0x0d250, 0x0d520, 0x0dd45,
    0x0b5a0, 0x056d0, 0x055b2, 0x049b0, 0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0,
    0x14b63, 0x09370, 0x049f8, 0x04970, 0x064b0, 0x168a6, 0x0ea50, 0x06aa0, 0x1a6c4, 0x0aae0,
    0x092e0, 0x0d2e3, 0x0c960, 0x0d557, 0x0d4a0, 0x0da50, 0x05d55, 0x056a0, 0x0a6d0, 0x055d4,
    0x052d0, 0x0a9b8, 0x0a950, 0x0b4a0, 0x0b6a6, 0x0ad50, 0x055a0, 0x0aba4, 0x0a5b0, 0x052b0,
    0x0b273, 0x06930, 0x07337, 0x06aa0, 0x0ad50, 0x14b55, 0x04b60, 0x0a570, 0x054e4, 0x0d160,
    0x0e968, 0x0d520, 0x0daa0, 0x16aa6, 0x056d0, 0x04ae0, 0x0a9d4, 0x0a2d0, 0x0d150, 0x0f252,
]
LUNAR_START = datetime.date(1900, 1, 31)
LUNAR_MONTHS = ["正月", "二月", "三月", "四月", "五月", "六月",
                "七月", "八月", "九月", "十月", "冬月", "腊月"]
LUNAR_DAYS = ["初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
              "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
              "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十"]


def _lunar_year_days(info):
    days = 29 * 12
    leap = info % 16
    if leap:
        days += 29 + ((info >> 16) % 2)
    info >>= 4
    for i in range(12):
        days += (info >> i) & 1
    return days


def lunar_text(d):
    """返回如「农历十月初九」"""
    offset = (d - LUNAR_START).days
    idx = 0
    while idx < len(LUNAR_YEAR_INFOS) and offset >= _lunar_year_days(LUNAR_YEAR_INFOS[idx]):
        offset -= _lunar_year_days(LUNAR_YEAR_INFOS[idx])
        idx += 1
    if idx >= len(LUNAR_YEAR_INFOS):
        return ""
    info = LUNAR_YEAR_INFOS[idx]
    leap = info % 16
    months = [(m, False) for m in range(1, 13)]
    if leap:
        months.insert(leap, (leap, True))
    for m, is_leap in months:
        if is_leap:
            days = 29 + (info >> 16) % 2
        else:
            days = 29 + ((info >> (16 - m)) % 2)
        if offset < days:
            day = offset + 1
            name = ("闰" if is_leap else "") + LUNAR_MONTHS[m - 1] + LUNAR_DAYS[day - 1]
            return "农历" + name
        offset -= days
    return ""


# ---------------------------------------------------------------------------
# 天气（后台线程拉取，失败时使用设计稿示例值）
# ---------------------------------------------------------------------------
class Weather:
    def __init__(self):
        self.desc, self.temp = WEATHER_FALLBACK
        self._stop = False

    def start(self):
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while not self._stop:
            try:
                url = ("https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f"
                       "&current=temperature_2m,weather_code&timezone=auto" % (WEATHER_LAT, WEATHER_LON))
                with urllib.request.urlopen(url, timeout=6) as r:
                    cur = json.loads(r.read().decode("utf-8"))["current"]
                code = int(cur.get("weather_code", -1))
                desc = WMO_TEXT.get(code, "晴")
                temp = int(round(float(cur["temperature_2m"])))
                self.desc, self.temp = desc, temp
            except Exception:
                pass
            for _ in range(WEATHER_REFRESH_SEC):
                if self._stop:
                    return
                _time.sleep(1)

    def stop(self):
        self._stop = True


# ---------------------------------------------------------------------------
# 字体路径（板端统一使用系统默认字体 SourceHanSansCN-Regular.otf）
# ---------------------------------------------------------------------------
def _first_existing(paths):
    for p in paths:
        if p and os.path.exists(p):
            return p
    return None


def _font_candidates():
    board = "/maixapp/share/font"
    win = r"C:\Windows\Fonts"
    board_font = os.path.join(board, "SourceHanSansCN-Regular.otf")
    return {
        "regular": [
            board_font,
            os.path.join(win, "msyhl.ttc"),
            os.path.join(win, "msyh.ttc"),
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ],
        "medium": [
            board_font,
            os.path.join(win, "msyhbd.ttc"),
            os.path.join(win, "msyh.ttc"),
        ],
        "heavy": [
            board_font,
            os.path.join(win, "seguibl.ttf"),
            os.path.join(win, "ariblk.ttf"),
            os.path.join(win, "msyhbd.ttc"),
        ],
    }


def _rgb565(buf, w, h, pil_img):
    """把 PIL RGB 图像写入 RGB565 小端字节缓冲"""
    px = pil_img.load()
    i = 0
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            buf[i] = v & 0xFF
            buf[i + 1] = (v >> 8) & 0xFF
            i += 2


def _hex_rgb(color):
    return ((color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF)


class Fonts:
    """字体管理：板端 FreeType 字体缓存；桌面预览用 Pillow 字体缓存"""

    def __init__(self):
        cands = _font_candidates()
        self.paths = {k: _first_existing(v) for k, v in cands.items()}
        for k in list(self.paths):
            if self.paths[k] is None:
                self.paths[k] = self.paths.get("regular")
        self._ft_cache = {}
        self._pil_cache = {}
        self.widgets = []          # 持有所有 Text 引用（桌面预览的 canvas 缓冲区不能被 GC）
        if not HAS_FREETYPE and self.paths.get("regular") is None:
            # 桌面极端情况：退回 Pillow 默认字体
            self.paths["regular"] = "default"
            self.paths["medium"] = "default"
            self.paths["heavy"] = "default"

    def ft(self, weight, size):
        key = (weight, size)
        if key not in self._ft_cache:
            path = self.paths.get(weight) or self.paths.get("regular")
            f = None
            if path:
                try:
                    f = lv.freetype_font_create(path, 0, int(size), 0)
                except Exception:
                    f = None
            self._ft_cache[key] = f
        return self._ft_cache[key]

    def pil(self, weight, size):
        key = (weight, size)
        if key not in self._pil_cache:
            path = self.paths.get(weight) or self.paths.get("regular")
            try:
                if not path or path == "default":
                    f = _PILImageFont.load_default(size=size)
                else:
                    f = _PILImageFont.truetype(path, size)
            except Exception:
                f = _PILImageFont.load_default(size=size)
            self._pil_cache[key] = f
        return self._pil_cache[key]

    def close(self):
        for f in self._ft_cache.values():
            if f is not None:
                try:
                    f.freetype_font_delete()
                except Exception:
                    pass
        self._ft_cache.clear()
        self._pil_cache.clear()
        self.widgets.clear()


# ---------------------------------------------------------------------------
# 文本控件封装
#   板端：lv.label + FreeType 字体
#   桌面：Pillow 渲染成 RGB565 位图 -> lv.canvas（因为桌面 wheel 未编译 FreeType）
#   坐标统一按「文字墨迹左上角」定位，便于对齐设计稿
# ---------------------------------------------------------------------------
class Text:
    def __init__(self, parent, fonts, text, weight, size, color, ink_x, ink_y, center=None, bg=C_BLACK):
        self.parent = parent
        self.fonts = fonts
        self.weight = weight
        self.size = size
        self.color = color
        self.bg = bg              # 仅桌面 Pillow 预览用：文字位图底色（板端 FreeType 透明底）
        self.ink_x = ink_x
        self.ink_y = ink_y
        self.center = center          # (cx, cy) 相对父容器内容区；给定时按中心对齐
        self._text = text
        self._buf = None
        self._w = 0
        self._h = 0
        fonts.widgets.append(self)
        if HAS_FREETYPE:
            self._build_ft()
        else:
            self._build_pil()

    # ---- FreeType ----
    def _build_ft(self):
        lab = lv.label(self.parent)
        self.widget = lab
        font = self.fonts.ft(self.weight, self.size)
        if font is not None:
            lab.set_style_text_font(font, 0)
        lab.set_style_text_color(lv.color_hex(self.color), 0)
        lab.set_text(self._text)
        if self.center is not None:
            lab.center()
        else:
            # 板端 FreeType(思源黑体) 实测：墨迹左上角 ≈ label 位置 + (0.04*size, 0.30*size)
            lab.set_pos(self.ink_x - int(round(self.size * 0.04)),
                        self.ink_y - int(round(self.size * 0.30)))

    # ---- Pillow -> canvas ----
    def _pil_bitmap(self, text):
        font = self.fonts.pil(self.weight, self.size)
        tmp = _PILImage.new("RGB", (8, 8), (0, 0, 0))
        d0 = _PILImageDraw.Draw(tmp)
        bbox = d0.multiline_textbbox((0, 0), text, font=font)
        w = max(1, bbox[2] - bbox[0])
        h = max(1, bbox[3] - bbox[1])
        im = _PILImage.new("RGB", (w, h), _hex_rgb(self.bg))
        d = _PILImageDraw.Draw(im)
        d.multiline_text((-bbox[0], -bbox[1]), text, font=font, fill=_hex_rgb(self.color))
        return im

    def _build_pil(self):
        im = self._pil_bitmap(self._text)
        w, h = im.size
        self._w, self._h = w, h
        self._buf = bytearray(w * h * 2)
        _rgb565(self._buf, w, h, im)
        cv = lv.canvas(self.parent)
        self.widget = cv
        cv.set_buffer(self._buf, w, h, lv.COLOR_FORMAT.RGB565)
        try:
            cv.remove_flag(lv.OBJ_FLAG.CLICKABLE)
            cv.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
        except Exception:
            pass
        self._place()

    def _place(self):
        if self.center is not None:
            cx, cy = self.center
            self.widget.set_pos(int(cx - self._w // 2), int(cy - self._h // 2))
        else:
            self.widget.set_pos(int(self.ink_x), int(self.ink_y))

    def set_text(self, text):
        if text == self._text:
            return
        self._text = text
        if HAS_FREETYPE:
            self.widget.set_text(text)
            try:
                self.widget.invalidate()
            except Exception:
                pass
        else:
            im = self._pil_bitmap(text)
            w, h = im.size
            self._w, self._h = w, h
            self._buf = bytearray(w * h * 2)
            _rgb565(self._buf, w, h, im)
            self.widget.set_buffer(self._buf, w, h, lv.COLOR_FORMAT.RGB565)
            self._place()

    def get_text(self):
        return self._text

    def move_to(self, ink_x, ink_y):
        """按墨迹左上角移动文本控件（用于指南针刻度文字动态排布）"""
        self.ink_x = ink_x
        self.ink_y = ink_y
        if HAS_FREETYPE:
            self.widget.set_pos(int(ink_x - round(self.size * 0.04)),
                                int(ink_y - round(self.size * 0.30)))
        else:
            self._place()

    def set_visible(self, visible):
        try:
            if visible:
                self.widget.remove_flag(lv.OBJ_FLAG.HIDDEN)
            else:
                self.widget.add_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 首页 UI
# ---------------------------------------------------------------------------
class CareStarUI:
    def __init__(self):
        self.fonts = Fonts()
        self.weather = Weather()
        self.selected = 1
        self.last_user = 0.0
        self._day = None
        self._weather_seen = None
        self._timers = []
        self._keep = []          # 保持 canvas 缓冲区的 Python 引用

        # 语音聆听状态
        self.mode = "home"       # home / listening / result / places / nav
        self._voice = None
        self._voice_q = []
        self._session_id = None
        self._nav_trace = None
        self._bus = erd.LocalBus()
        self._bus.subscribe("NAV_DESTINATION", self._on_destination)
        self._voice_lock = threading.Lock()
        self._pulse_t = 0.0
        self._pending_places = None
        self._switch_at = None
        self._places_page = None
        self._places_texts = []
        self._nav_page = None
        self._nav_texts = []
        self.selected_place = None

        # 步行导航状态
        self._cam = None
        self._nav_busy = False
        self._nav_cam_fail = False
        self._nav_cam_buf = None
        self._nav_cam_canvas = None
        self._prev_gray = None
        self._target_bearing = None
        self._nav_distance = None
        self._heading = 0.0
        self._nav_ticks = []
        self._nav_labels = []
        self._nav_target_line = None
        self._nav_center_tick = None
        self._nav_icon_canvas = None
        self._nav_icon_buf = None
        self._nav_icon_key = None
        self._nav_dir_text = None
        self._nav_dist_text = None
        self._nav_gps_text = None
        self._nav_arrows = {}
        self._dest = None
        self._nav_steps = []
        self._step_idx = 0
        self._step_action = ""
        self._arrived = False
        self._sim_lat = None
        self._sim_lon = None
        self._last_bus_check = 0.0
        self._bus_checking = False
        self._bus_demo_done = False
        self._bus_page = None
        self._bus_texts = []
        self._last_progress = 0.0
        self._press_start = None
        self._card_press = None
        self._ring_fixed = False

        # 触摸状态（导航/公交页：左右滑动调朝向；长按由 LVGL 事件 + _on_pulse 触发）
        self._ts = None
        self._touch_down = None
        self._touch_start_x = 0
        self._touch_last_x = 0
        self._touch_dragging = False
        self._touch_skip_fired = False
        self._screen_latched = False

        # 闪光灯 / 乘车页（地铁/公交）/ TTS 播报去重
        self._light = None
        self._flash_on = False
        self._flash_btn = None
        self._flash_canvas = None
        self._flash_buf = None
        self._flash_buf_off = None
        self._flash_buf_on = None
        self._transit_page = None
        self._transit_texts = []
        self._transit_key = None
        self._spoken_key = None

        # 障碍物检测（MiniCPM-o 5）：左侧提醒卡片 + 最新摄像头帧
        self._obs_det = None
        self._obs_frame = None
        self._obs_frame_t = 0.0
        self._obs_card = None
        self._obs_text = None
        self._obstacle_until = 0.0

        self._build()

    def _cur_step(self):
        steps = self._nav_steps or []
        if 0 <= self._step_idx < len(steps):
            return steps[self._step_idx]
        return None

    @staticmethod
    def _anim(on):
        try:
            return lv.ANIM_ENABLE.ON if on else lv.ANIM_ENABLE.OFF
        except Exception:
            return bool(on)

    @staticmethod
    def _no_scroll(obj):
        try:
            obj.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
        except Exception:
            pass

    def _bind_screen_press(self, obj):
        """整屏按住事件：PRESSED 记录时间，RELEASED/PRESS_LOST 取消（长按由 _on_pulse 判定）"""
        try:
            obj.add_flag(lv.OBJ_FLAG.CLICKABLE)
        except Exception:
            pass
        obj.add_event_cb(self._on_screen_press_start, lv.EVENT.PRESSED, None)
        obj.add_event_cb(self._on_press_end, lv.EVENT.RELEASED, None)
        obj.add_event_cb(self._on_press_end, lv.EVENT.PRESS_LOST, None)

    # ---- 构建界面 ----
    def _build(self):
        f = self.fonts
        scr = lv.screen_active()
        scr.set_style_bg_color(lv.color_hex(C_BLACK), 0)
        scr.set_style_bg_opa(lv.OPA.COVER, 0)
        scr.set_style_border_width(0, 0)
        scr.set_style_pad_all(0, 0)
        self._no_scroll(scr)
        self.scr = scr

        # 右侧金色横向渐变（黑 -> #C0A900）
        grad = lv.obj(scr)
        grad.set_pos(GRAD_X, 0)
        grad.set_size(W - GRAD_X, H)
        grad.set_style_radius(0, 0)
        grad.set_style_border_width(0, 0)
        grad.set_style_pad_all(0, 0)
        grad.set_style_bg_opa(lv.OPA.COVER, 0)
        grad.set_style_bg_color(lv.color_hex(C_BLACK), 0)
        grad.set_style_bg_grad_color(lv.color_hex(C_GRAD_END), 0)
        grad.set_style_bg_grad_dir(lv.GRAD_DIR.HOR, 0)
        self._no_scroll(grad)
        self.grad = grad

        # 天气行：雾 12 摄氏度
        self.txt_wu = Text(scr, f, WEATHER_FALLBACK[0], "regular", 72, C_WHITE, 38, 63)
        self.txt_temp = Text(scr, f, str(WEATHER_FALLBACK[1]), "heavy", 80, C_CYAN, 134, 59)
        self.txt_unit = Text(scr, f, "摄氏度", "regular", 32, C_WHITE, 220, 67)

        # 农历 + 时间
        today = datetime.date.today()
        self.txt_lunar = Text(scr, f, lunar_text(today), "medium", 36, C_AMBER, 40, 156)
        self.txt_time = Text(scr, f, "", "heavy", 33, C_WHITE, 41, 204)
        self._day = today

        # 语音助手入口：双环 + 文案
        self.ring_small = self._ring_canvas(scr, "assets/ring_small.bin", 42, 390, 40)
        self.txt_prompt = Text(scr, f, "今天想去哪儿？", "regular", 40, C_WHITE, 91, 392)
        self.btn_voice = lv.obj(scr)
        self.btn_voice.set_pos(34, 376)
        self.btn_voice.set_size(360, 68)
        self.btn_voice.set_style_bg_opa(lv.OPA.TRANSP, 0)
        self.btn_voice.set_style_border_width(0, 0)
        self.btn_voice.set_style_pad_all(0, 0)
        self.btn_voice.add_event_cb(self._on_press_start, lv.EVENT.PRESSED, None)
        self.btn_voice.add_event_cb(self._on_press_end, lv.EVENT.RELEASED, None)
        self.btn_voice.add_event_cb(self._on_press_end, lv.EVENT.PRESS_LOST, None)

        # 右侧地点卡片列
        self._build_column()

        # 聆听结果文本（顶部：用户说的话；下方：V-4.7 的回答）
        self.txt_said = Text(scr, f, " ", "regular", 38, C_WHITE, 40, 62)
        self.txt_reply = Text(scr, f, " ", "regular", 30, C_AMBER, 40, 204)
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)

        # 聆听时覆盖全屏的透明点击层：轻触返回首页
        self.tap_layer = lv.obj(scr)
        self.tap_layer.set_pos(0, 0)
        self.tap_layer.set_size(W, H)
        self.tap_layer.set_style_bg_opa(lv.OPA.TRANSP, 0)
        self.tap_layer.set_style_border_width(0, 0)
        self.tap_layer.set_style_pad_all(0, 0)
        self.tap_layer.add_flag(lv.OBJ_FLAG.CLICKABLE)
        self._no_scroll(self.tap_layer)
        self.tap_layer.add_event_cb(self._on_press_start, lv.EVENT.PRESSED, None)
        self.tap_layer.add_event_cb(self._on_press_end, lv.EVENT.RELEASED, None)
        self.tap_layer.add_event_cb(self._on_press_end, lv.EVENT.PRESS_LOST, None)
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)

        # 首页需要隐藏/恢复的组件（蓝色圆环 + 提示文案除外）
        self.home_widgets = [grad, self.txt_wu.widget, self.txt_temp.widget, self.txt_unit.widget,
                             self.txt_lunar.widget, self.txt_time.widget, self.col]

        # 定时器：时间 / 轮播 / 语音事件轮询 / 圆环呼吸
        self._timers.append(lv.timer_create(self._on_tick, 500, None))
        self._timers.append(lv.timer_create(self._on_rotate, 7000, None))
        self._timers.append(lv.timer_create(self._on_voice_poll, 100, None))
        self._timers.append(lv.timer_create(self._on_pulse, 40, None))

        self._refresh_time()
        self.weather.start()

    def _ring_canvas(self, parent, asset, x, y, size):
        """双环图标：预渲染的 RGB565 位图画到 canvas（避免 LVGL arc 的旋钮）"""
        with open(os.path.join(HERE, asset), "rb") as fp:
            buf = bytearray(fp.read())
        self._keep.append(buf)
        cv = lv.canvas(parent)
        cv.set_buffer(buf, size, size, lv.COLOR_FORMAT.RGB565)
        cv.set_pos(x, y)
        try:
            cv.remove_flag(lv.OBJ_FLAG.CLICKABLE)
            cv.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
        except Exception:
            pass
        return cv

    def _build_column(self):
        col = lv.obj(self.scr)
        col.set_pos(COL_X, 0)
        col.set_size(COL_W, H)
        col.set_style_bg_opa(lv.OPA.TRANSP, 0)
        col.set_style_border_width(0, 0)
        col.set_style_radius(0, 0)
        col.set_style_pad_all(0, 0)
        col.set_style_pad_row(0, 0)
        col.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        col.set_flex_align(lv.FLEX_ALIGN.START, lv.FLEX_ALIGN.END, lv.FLEX_ALIGN.START)
        col.set_scroll_dir(lv.DIR.VER)
        col.set_scrollbar_mode(lv.SCROLLBAR_MODE.OFF)
        col.add_event_cb(self._on_col_press, lv.EVENT.PRESSED, None)
        self.col = col
        self.cards = []
        self.pills = []
        self.card_y = [0] * len(PLACES)
        for i, place in enumerate(PLACES):
            card = lv.obj(col)
            card.set_size(CARD_W, CARD_H)
            card.set_style_radius(0, 0)
            card.set_style_bg_color(lv.color_hex(C_BLACK), 0)
            card.set_style_bg_opa(lv.OPA.COVER, 0)
            card.set_style_border_width(2, 0)
            card.set_style_border_color(lv.color_hex(C_WHITE), 0)
            card.set_style_border_opa(lv.OPA.COVER, 0)
            card.set_style_pad_all(0, 0)
            self._no_scroll(card)
            card.add_flag(lv.OBJ_FLAG.CLICKABLE)

            # 卡片照片：RGB565 原始数据画到 canvas，避免依赖 PNG 解码
            with open(os.path.join(HERE, place["img"]), "rb") as fp:
                buf = bytearray(fp.read())
            self._keep.append(buf)
            cv = lv.canvas(card)
            cv.set_buffer(buf, CARD_W - 4, CARD_H - 4, lv.COLOR_FORMAT.RGB565)
            cv.set_pos(0, 0)
            try:
                cv.remove_flag(lv.OBJ_FLAG.CLICKABLE)
                cv.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
            except Exception:
                pass
            card.add_event_cb(lambda e, idx=i: self._on_card_click(idx), lv.EVENT.CLICKED, None)
            card.add_event_cb(lambda e, idx=i: self._on_card_press_start(idx), lv.EVENT.PRESSED, None)
            card.add_event_cb(self._on_card_press_end, lv.EVENT.RELEASED, None)
            card.add_event_cb(self._on_card_press_end, lv.EVENT.PRESS_LOST, None)
            self.cards.append(card)

            pill = lv.obj(col)
            pill.set_size(PILL_W, PILL_H)
            pill.set_style_radius(PILL_H // 2, 0)
            pill.set_style_bg_color(lv.color_hex(C_BLACK), 0)
            pill.set_style_bg_opa(lv.OPA.COVER, 0)
            pill.set_style_border_width(2, 0)
            pill.set_style_border_color(lv.color_hex(C_WHITE), 0)
            pill.set_style_border_opa(lv.OPA.COVER, 0)
            pill.set_style_pad_all(0, 0)
            self._no_scroll(pill)
            # 药丸内容区 = (PILL_W-4) x (PILL_H-4)，文字居中
            Text(pill, self.fonts, place["name"], "regular", 28, C_WHITE, 0, 0,
                 center=((PILL_W - 4) // 2, (PILL_H - 4) // 2))
            self.pills.append(pill)
        self._select(self.selected, scroll=False)

    # ---- 选中逻辑 ----
    def _layout_positions(self, selected):
        y = 0
        for i in range(len(PLACES)):
            self.card_y[i] = y
            y += CARD_H
            if i == selected:
                y += PILL_GAP + PILL_H + GAP
            else:
                y += GAP
        return y - GAP

    def _select(self, idx, scroll=True, anim=True):
        idx %= len(PLACES)
        self.selected = idx
        for i, (card, pill) in enumerate(zip(self.cards, self.pills)):
            if i == idx:
                card.set_style_margin_bottom(PILL_GAP, 0)
                pill.remove_flag(lv.OBJ_FLAG.HIDDEN)
                pill.set_style_margin_bottom(GAP, 0)
            else:
                card.set_style_margin_bottom(GAP, 0)
                pill.add_flag(lv.OBJ_FLAG.HIDDEN)
        self.col.update_layout()
        content_h = self._layout_positions(idx)
        target = self.card_y[idx] - SCROLL_TOP if idx > 0 else 0
        max_scroll = max(0, content_h - H)
        target = max(0, min(target, max_scroll))
        try:
            self.col.scroll_to_y(target, self._anim(anim and scroll))
        except Exception:
            pass

    def _on_card_click(self, idx):
        self.last_user = _time.time()
        if idx != self.selected:
            self._select(idx, scroll=True, anim=True)

    def _on_col_press(self, e=None):
        self.last_user = _time.time()

    def _on_card_press_start(self, idx):
        self._card_press = (idx, _time.time())

    def _on_card_press_end(self, e=None):
        self._card_press = None

    # ---- 定时器 ----
    def _on_tick(self, timer=None):
        if self.mode != "home":
            return
        self._refresh_time()
        if (self.weather.desc, self.weather.temp) != self._weather_seen:
            self._weather_seen = (self.weather.desc, self.weather.temp)
            self.txt_wu.set_text(self.weather.desc)
            self.txt_temp.set_text(str(self.weather.temp))

    def _refresh_time(self):
        now = datetime.datetime.now()
        t = "%02d : %02d" % (now.hour, now.minute)
        if self.txt_time.get_text() != t:
            self.txt_time.set_text(t)
        today = now.date()
        if today != self._day:
            self._day = today
            self.txt_lunar.set_text(lunar_text(today))

    def _on_rotate(self, timer=None):
        if self.mode != "home":
            return
        if _time.time() - self.last_user < 15:
            return
        self._select(self.selected + 1, scroll=True, anim=True)

    def _on_pulse(self, timer=None):
        if self.mode in ("listening", "searching"):
            self._ring_fixed = False
            k = (math.sin((_time.time() - self._pulse_t) * 4.0) + 1.0) / 2.0
            try:
                self.ring_small.set_style_opa(int(140 + 115 * k), 0)
            except Exception:
                pass
        elif not self._ring_fixed:
            self._ring_fixed = True
            try:
                self.ring_small.set_style_opa(255, 0)
            except Exception:
                pass
        now = _time.time()
        # 长按检测：首页「今天想去哪儿？」长按 3 秒自动查找地点；
        # 导航/公交页长按屏幕跳过当前路段；结果页长按返回首页
        if self._press_start is not None:
            need = 3.0 if self.mode == "home" else 1.2
            if now - self._press_start >= need:
                self._press_start = None
                if self.mode == "home":
                    self._start_voice_listen()
                elif self.mode in ("nav", "bus"):
                    self._screen_latched = True
                    self._skip_step()
                elif self.mode == "result":
                    self._go_home()
        # 长按右侧地点卡片 3 秒：以该卡片地点名为关键词查高德
        if self._card_press is not None and self.mode == "home":
            idx, t0 = self._card_press
            if now - t0 >= 3.0:
                self._card_press = None
                self._start_place_search(PLACES[idx]["name"])
        # 桌面预览（无摄像头/无传感器）：模拟用户慢慢向右转，直到与目标方向对齐
        if self.mode == "nav":
            if not HAS_MAIX:
                delta = 180.0
                st = self._cur_step()
                if st is None or st.get("kind") != "bus":
                    if self._target_bearing is not None:
                        delta = ((self._target_bearing - self._heading + 180.0) % 360.0) - 180.0
                        if abs(delta) > 1.0:
                            self._heading = (self._heading + (1.0 if delta > 0 else -1.0)) % 360.0
                if now - self._last_progress > 1.0:
                    self._last_progress = now
                    self._update_nav_progress()
                if (os.environ.get("CARESTAR_BUS_DEMO") == "1" and self._target_bearing is not None
                        and not self._bus_demo_done and abs(delta) < 6.0):
                    self._bus_demo_done = True
                    self._show_bus({
                        "name": "景山后街(公交站)", "distance": 12,
                        "lines": [
                            {"name": "58路", "direction": "开往 颐和园", "eta": 1},
                            {"name": "5路", "direction": "开往 祁家豁子", "eta": 4},
                            {"name": "观光3线", "direction": "开往 前门", "eta": 9},
                        ],
                    })
                else:
                    self._update_nav_ui()
            return
        # 橙色回复出现后等待 2 秒 -> 切到地点列表页
        if self.mode in ("result", "searching") and self._switch_at is not None and now >= self._switch_at:
            self._switch_at = None
            places = self._pending_places or []
            self._pending_places = None
            if places:
                self._show_places(places)

    # ---- 长按/松手（首页按钮、屏幕统一） ----
    def _post_voice(self, msg):
        with self._voice_lock:
            self._voice_q.append(msg)

    def _on_press_start(self, e=None):
        self._press_start = _time.time()

    def _on_press_end(self, e=None):
        self._press_start = None
        if self.mode == "listening":
            self._finish_listening()

    def _finish_listening(self):
        """松手：立即把「正在聆听」改为「请稍候」，并让语音会话尽快结束录音进入转写"""
        if self.mode != "listening":
            return
        if self.txt_prompt.get_text() != "请稍候":
            self.txt_prompt.set_text("请稍候")
        v = self._voice
        if v is not None:
            try:
                v.finish()
            except Exception:
                pass

    def _on_screen_press_start(self, e=None):
        """导航页/乘车页/公交站页整屏按住：记录按下时间（长按由 _on_pulse 判定）"""
        if self._screen_latched:
            return
        self._press_start = _time.time()

    # ---- 长按下方「今天想去哪儿？」3 秒：进入语音聆听（不以右侧预设地点为参考） ----
    def _start_voice_listen(self):
        if self.mode != "home":
            return
        self.mode = "listening"
        self._pulse_t = _time.time()
        self._pending_places = None
        self._places_list = []
        self._switch_at = None
        for w in self.home_widgets:
            try:
                w.add_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_text("正在聆听")
        self.txt_prompt.set_visible(True)
        try:
            self.ring_small.remove_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)
        with self._voice_lock:
            self._voice_q.clear()
        if self._voice is not None:
            try:
                self._voice.stop_flag.set()
            except Exception:
                pass
        session_id = uuid.uuid4().hex
        self._session_id = session_id
        session = VoiceSession(lambda msg: self._post_voice(dict(msg, session=session_id)))
        self._voice = session
        self._voice.start()

    # ---- 长按右侧地点卡片 3 秒：以该地点名为关键词用高德查找 ----
    def _start_place_search(self, keyword):
        if self.mode != "home":
            return
        self.mode = "searching"
        self._pulse_t = _time.time()
        self._pending_places = None
        self._places_list = []
        self._switch_at = None
        for w in self.home_widgets:
            try:
                w.add_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_text("正在查找地点…")
        self.txt_prompt.set_visible(True)
        try:
            self.ring_small.remove_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)
        with self._voice_lock:
            self._voice_q.clear()
        self._bus.publish(erd.navigation_call(keyword, keyword))

    def _on_destination(self, call):
        keyword = call["slots"]["destination"]
        self._nav_trace = call["trace_id"]
        threading.Thread(target=self._auto_search_worker,
                         args=(keyword, self._nav_trace), daemon=True).start()

    def _auto_search_worker(self, keyword, trace):
        try:
            places = navigation_places(keyword)
        except Exception:
            self._post_voice({"type": "error", "trace": trace, "text": "地点查询失败，请稍后再试"})
            return
        if places:
            self._post_voice({"type": "places", "trace": trace, "places": places,
                              "text": "已为您查找到%d个地点" % len(places)})
        else:
            self._post_voice({"type": "error", "trace": trace, "text": "未查找到相关地点，请换个说法再试试"})

    # ---- 返回首页，清理所有中间页面 ----
    def _go_home(self):
        self._session_id = None
        self._nav_trace = None
        if self._voice is not None:
            try:
                self._voice.stop_flag.set()
            except Exception:
                pass
            self._voice = None
        self._clear_places_page()
        self._clear_nav_page()
        self._clear_bus_page()
        self.mode = "home"
        self.last_user = _time.time()
        self._pending_places = None
        self._switch_at = None
        self._press_start = None
        self._card_press = None
        self._screen_latched = False
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_text("今天想去哪儿？")
        self.txt_prompt.set_visible(True)
        try:
            self.ring_small.remove_flag(lv.OBJ_FLAG.HIDDEN)
            self.ring_small.set_style_opa(255, 0)
        except Exception:
            pass
        for w in self.home_widgets:
            try:
                w.remove_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self._refresh_time()

    _exit_listening = _go_home

    # ---- 地点列表页 ----
    def _clear_places_page(self):
        if self._places_page is not None:
            try:
                lv.obj.delete(self._places_page)
            except Exception:
                pass
            self._places_page = None
        for t in self._places_texts:
            try:
                self.fonts.widgets.remove(t)
            except Exception:
                pass
        self._places_texts = []

    def _show_places(self, places):
        self.mode = "places"
        self._clear_places_page()
        self._clear_nav_page()
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_visible(False)
        try:
            self.ring_small.add_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)

        page = lv.obj(self.scr)
        page.set_pos(0, 0)
        page.set_size(W, H)
        page.set_style_bg_color(lv.color_hex(C_BLACK), 0)
        page.set_style_bg_opa(lv.OPA.COVER, 0)
        page.set_style_border_width(0, 0)
        page.set_style_pad_all(0, 0)
        self._no_scroll(page)
        self._places_page = page

        f = self.fonts
        self._places_texts.append(Text(page, f, "请选择您想去的地方", "medium", 26, C_AMBER, 40, 26))
        self._places_texts.append(Text(page, f, "请核对地址，点击地点开始导航",
                                       "regular", 18, C_MUTED, 40, 62))

        n = min(len(places), PLACE_COUNT)
        for i in range(n):
            p = places[i]
            row = lv.obj(page)
            row.set_pos(40, 96 + i * 74)
            row.set_size(W - 80, 66)
            row.set_style_radius(0, 0)
            row.set_style_bg_color(lv.color_hex(0x101010), 0)
            row.set_style_bg_opa(lv.OPA.COVER, 0)
            row.set_style_border_width(2, 0)
            row.set_style_border_color(lv.color_hex(C_AMBER if i == 0 else 0x3A3A3A), 0)
            row.set_style_border_opa(lv.OPA.COVER, 0)
            row.set_style_pad_all(0, 0)
            self._no_scroll(row)
            row.add_flag(lv.OBJ_FLAG.CLICKABLE)
            row.add_event_cb(lambda e, idx=i: self._on_place_click(idx), lv.EVENT.CLICKED, None)

            name = p.get("name", "")
            if len(name) > 18:
                name = name[:18] + "…"
            addr = p.get("address", "")
            if len(addr) > 26:
                addr = addr[:26] + "…"
            self._places_texts.append(Text(row, f, name, "medium", 27, C_WHITE, 20, 8))
            if addr:
                self._places_texts.append(Text(row, f, addr, "regular", 18, C_MUTED, 20, 42))
            self._places_texts.append(Text(row, f, str(i + 1), "regular", 22,
                                           C_AMBER if i == 0 else C_MUTED, W - 80 - 34, 20))

        self._speak("请选择您想去的地方")

    def _on_place_click(self, idx):
        if self.mode != "places":
            return
        self._navigate_to(idx)

    # ---- 步行导航页 ----
    def _close_nav_camera(self):
        if self._cam is not None:
            try:
                self._cam.close()
            except Exception:
                pass
            self._cam = None
        if self._nav_busy:
            self._nav_busy = False
            _clear_busy()
        self._prev_gray = None

    def _stop_obstacle_detector(self):
        if self._obs_det is not None:
            try:
                self._obs_det.stop()
            except Exception:
                pass
            self._obs_det = None
        self._obs_frame = None
        self._obs_frame_t = 0.0
        self._obstacle_until = 0.0

    def _start_obstacle_detector(self):
        if not HAS_MAIX or self._obs_det is not None:
            return
        if not o5_api_key():
            return
        try:
            self._obs_det = ObstacleDetector(self._get_obs_frame, self._post_voice)
            self._obs_det.start()
        except Exception:
            self._obs_det = None

    def _get_obs_frame(self):
        return self._obs_frame, self._obs_frame_t

    def _clear_nav_page(self):
        self._stop_obstacle_detector()
        self._close_nav_camera()
        try:
            if self._flash_on or self._light is not None:
                self._set_flash(False)
        except Exception:
            pass
        self._clear_transit_page()
        if self._nav_page is not None:
            try:
                lv.obj.delete(self._nav_page)
            except Exception:
                pass
            self._nav_page = None
        for t in self._nav_texts:
            try:
                self.fonts.widgets.remove(t)
            except Exception:
                pass
        self._nav_texts = []
        self._nav_ticks = []
        self._nav_labels = []
        self._nav_target_line = None
        self._nav_center_tick = None
        self._nav_icon_canvas = None
        self._nav_icon_buf = None
        self._nav_icon_key = None
        self._nav_dir_text = None
        self._nav_dist_text = None
        self._nav_gps_text = None
        self._nav_cam_canvas = None
        self._nav_cam_buf = None
        self._flash_btn = None
        self._flash_canvas = None
        self._flash_buf = None
        self._obs_card = None
        self._obs_text = None
        self._target_bearing = None
        self._nav_distance = None
        self._nav_cam_fail = False
        self._heading = 0.0
        self._dest = None
        self._nav_steps = []
        self._step_idx = 0
        self._step_action = ""
        self._arrived = False
        self._sim_lat = None
        self._sim_lon = None
        self._last_bus_check = 0.0
        self._bus_checking = False
        self._bus_demo_done = False
        self._last_progress = 0.0
        self._spoken_key = None
        self._clear_bus_page()

    # ---- 闪光灯（启用摄像头时可用，右上角按钮） ----
    def _load_flash_bufs(self):
        """加载手电筒按钮两态位图（70x70 RGB565）：关=深色底白图标，开=蓝底白图标"""
        if self._flash_buf_off is not None and self._flash_buf_on is not None:
            return
        try:
            with open(os.path.join(HERE, "assets", "flash_off.bin"), "rb") as fp:
                self._flash_buf_off = fp.read()
            with open(os.path.join(HERE, "assets", "flash_on.bin"), "rb") as fp:
                self._flash_buf_on = fp.read()
        except Exception:
            off = bytearray(70 * 70 * 2)
            on = bytearray(70 * 70 * 2)
            for i in range(0, len(off), 2):
                off[i] = 0x0C
                on[i] = 0x5F
                on[i + 1] = 0x04   # RGB565 近似 #0088FF
            self._flash_buf_off = bytes(off)
            self._flash_buf_on = bytes(on)

    def _set_flash(self, on):
        on = bool(on)
        if HAS_MAIX:
            try:
                if self._light is None:
                    from maix import light
                    self._light = light.Light()
                if on:
                    self._light.on()
                else:
                    self._light.off()
            except Exception:
                pass
        self._flash_on = on
        try:
            # 手电筒按钮：关=深色底白图标，开=蓝底白图标（70x70 位图切换）
            src = self._flash_buf_on if on else self._flash_buf_off
            if src is not None and self._flash_buf is not None and self._flash_canvas is not None:
                self._flash_buf[:] = src
                self._flash_canvas.invalidate()
        except Exception:
            pass

    def _on_flash_click(self, e=None):
        self._set_flash(not self._flash_on)

    # ---- TTS 播报 ----
    @staticmethod
    def _speak(text, private=False):
        if TTS_DEV is not None and text:
            try:
                TTS_DEV.say(text)
            except Exception:
                pass
        if text and not private and erd is not None:
            try:
                _erd_publish(erd.tts_calling_param({"tts_text": text}, {"priority": 3}))
            except Exception:
                pass

    def _speak_step(self):
        st = self._cur_step()
        key = (self._step_idx, self._arrived, (st or {}).get("line"), (st or {}).get("from"))
        if key == self._spoken_key:
            return
        self._spoken_key = key
        if self._arrived:
            arrived = "已到达目的地"
            landmark = destination_prompt(self.selected_place)
            if landmark:
                arrived += "，" + landmark
            self._speak(arrived)
            return
        if st is None:
            return
        if st.get("kind") == "bus":
            line = st.get("line", "公交")
            parts = ["请乘坐%s" % line]
            if st.get("to"):
                parts.append("开往%s方向" % st.get("to"))
            if st.get("from"):
                parts.append("在%s站上车" % st.get("from"))
            if st.get("via_num"):
                parts.append("乘坐%s站" % st.get("via_num"))
            if st.get("to"):
                parts.append("到%s站下车" % st.get("to"))
            self._speak("，".join(parts))
        else:
            message = format_walk_message(
                target_bearing=self._target_bearing,
                heading=self._heading,
                action=st.get("action"),
                distance_m=st.get("distance"),
                destination=self.selected_place,
                include_destination=self._step_idx == len(self._nav_steps) - 1,
            )
            self._speak(message["spoken_text"])

    # ---- 乘车页（地铁/公交）：关闭摄像头，屏幕中间显示主题色/线路/方向/目的站 ----
    def _clear_transit_page(self):
        if self._transit_page is not None:
            try:
                lv.obj.delete(self._transit_page)
            except Exception:
                pass
            self._transit_page = None
        for t in self._transit_texts:
            try:
                self.fonts.widgets.remove(t)
            except Exception:
                pass
        self._transit_texts = []
        self._transit_key = None
        self._press_start = None
        if self._nav_page is not None:
            try:
                self._nav_page.remove_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass

    def _show_transit(self, st):
        line = st.get("line", "公交")
        typ = st.get("type") or ""
        color, is_metro = _transit_color(line, typ)
        key = (line, st.get("from"), st.get("to"), st.get("via_num"))
        if self._transit_page is not None and self._transit_key == key:
            return
        # 关闭摄像头与闪光灯
        self._clear_transit_page()
        self._close_nav_camera()
        try:
            if self._flash_on or self._light is not None:
                self._set_flash(False)
        except Exception:
            pass
        if self._nav_page is not None:
            try:
                self._nav_page.add_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self._transit_key = key
        page = lv.obj(self.scr)
        page.set_pos(0, 0)
        page.set_size(W, H)
        page.set_style_bg_color(lv.color_hex(C_BLACK), 0)
        page.set_style_bg_opa(lv.OPA.COVER, 0)
        page.set_style_border_width(0, 0)
        page.set_style_pad_all(0, 0)
        self._no_scroll(page)
        self._bind_screen_press(page)
        self._press_start = None
        self._transit_page = page
        f = self.fonts

        big, suffix = _split_transit_line(line)

        def add_at(txt, weight, size, col, x, ink_y, bg=C_BLACK):
            t = Text(page, f, txt, weight, size, col, int(x), int(ink_y), bg=bg)
            self._transit_texts.append(t)
            return t

        # 线路主标识：大号数字/名称 + 主题色徽标（地铁1号线 -> [1] [号线]；5路 -> [5] [路]）
        font_big = 56 if len(big) <= 2 else 44
        while font_big > 30 and text_px_width(big, font_big) > 150:
            font_big -= 4
        bw = text_px_width(big, font_big)
        add_at(big, "medium", font_big, C_WHITE, 40, 50 + (80 - font_big) // 2)
        badge_x = max(80, 40 + bw + 12) if suffix else (40 + bw + 24)
        if suffix:
            badge = lv.obj(page)
            badge.set_pos(badge_x, 70)
            badge.set_size(110, 48)
            badge.set_style_radius(0, 0)
            badge.set_style_bg_color(lv.color_hex(color), 0)
            badge.set_style_bg_opa(lv.OPA.COVER, 0)
            badge.set_style_border_width(2, 0)
            badge.set_style_border_color(lv.color_hex(C_WHITE), 0)
            badge.set_style_border_opa(lv.OPA.COVER, 0)
            badge.set_style_pad_all(0, 0)
            self._no_scroll(badge)
            try:
                badge.remove_flag(lv.OBJ_FLAG.CLICKABLE)
            except Exception:
                pass
            st_txt = Text(badge, f, suffix, "medium", 33, C_WHITE, 0, 0, center=(55, 24), bg=color)
            self._transit_texts.append(st_txt)
            dir_x = badge_x + 110 + 20
        else:
            dir_x = badge_x

        to = st.get("to") or ""
        frm = st.get("from") or ""
        via = st.get("via_num") or ""

        # 开往 XX 方向（右侧一行，超宽自动缩小字号）
        if to:
            dtext = "开往 %s 方向" % to
            dsize = 36
            while dsize > 20 and dir_x + text_px_width(dtext, dsize) > W - 16:
                dsize -= 2
            add_at(dtext, "medium", dsize, C_WHITE, dir_x, 70 + (52 - dsize) // 2)

        # 您在 XX 站上车
        if frm:
            bsize = 30
            btext = "您在 %s 站上车" % frm
            while bsize > 20 and 43 + text_px_width(btext, bsize) > W - 16:
                bsize -= 2
            add_at(btext, "regular", bsize, C_MUTED, 43, 142)

        # 请坐 N 站 / 在 XX 站下车（两行大字，第二行琥珀色强调）
        if to:
            line1 = ("请坐 %s 站" % via) if via else "请上车"
            ssize = 48
            while ssize > 28 and 43 + text_px_width("在 %s 站下车" % to, ssize) > W - 16:
                ssize -= 4
            add_at(line1, "medium", ssize, C_WHITE, 43, 297 + (70 - ssize) // 2)
            add_at("在 %s 站下车" % to, "medium", ssize, C_AMBER, 43, 367 + (70 - ssize) // 2)

        hint = "长按屏幕可跳过本段"
        add_at(hint, "regular", 18, 0x666666, 320 - text_px_width(hint, 18) // 2, 446)
        self._speak_step()

    def _navigate_to(self, idx):
        places = self._places_list or []
        if not places:
            self._go_home()
            return
        idx = max(0, min(idx, len(places) - 1))
        place = places[idx]
        self.selected_place = place
        self.mode = "nav"
        self._clear_places_page()
        self._clear_nav_page()
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_visible(False)
        try:
            self.ring_small.add_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)

        page = lv.obj(self.scr)
        page.set_pos(0, 0)
        page.set_size(W, H)
        page.set_style_bg_color(lv.color_hex(0x050505), 0)
        page.set_style_bg_opa(lv.OPA.COVER, 0)
        page.set_style_border_width(0, 0)
        page.set_style_pad_all(0, 0)
        self._no_scroll(page)
        self._bind_screen_press(page)
        self._nav_page = page

        # 1) 全屏摄像头实时画面（RGB565 canvas，进入后由 nav_step 刷新）
        self._nav_cam_buf = bytearray(W * H * 2)
        for i in range(1, len(self._nav_cam_buf), 2):
            self._nav_cam_buf[i] = 0x08   # 深色底，等待摄像头画面
        cv = lv.canvas(page)
        cv.set_buffer(self._nav_cam_buf, W, H, lv.COLOR_FORMAT.RGB565)
        cv.set_pos(0, 0)
        try:
            cv.remove_flag(lv.OBJ_FLAG.CLICKABLE)
            cv.remove_flag(lv.OBJ_FLAG.SCROLLABLE)
        except Exception:
            pass
        self._nav_cam_canvas = cv

        # 2) 左上角：图标 + 向哪边走的大字导航
        panel = lv.obj(page)
        panel.set_pos(20, 20)
        panel.set_size(380, 118)
        panel.set_style_radius(0, 0)
        panel.set_style_bg_color(lv.color_hex(0x0C0C0C), 0)
        panel.set_style_bg_opa(lv.OPA.COVER, 0)
        panel.set_style_border_width(0, 0)
        panel.set_style_pad_all(0, 0)
        self._no_scroll(panel)
        try:
            panel.remove_flag(lv.OBJ_FLAG_CLICKABLE)
        except Exception:
            pass

        self._nav_icon_buf = bytearray(64 * 64 * 2)
        ic = lv.canvas(panel)
        ic.set_buffer(self._nav_icon_buf, 64, 64, lv.COLOR_FORMAT.RGB565)
        ic.set_pos(14, 26)
        try:
            ic.remove_flag(lv.OBJ_FLAG_CLICKABLE)
            ic.remove_flag(lv.OBJ_FLAG_SCROLLABLE)
        except Exception:
            pass
        self._nav_icon_canvas = ic
        self._nav_icon_key = None

        f = self.fonts
        self._nav_dir_text = Text(panel, f, "正在规划路线…", "medium", 36, C_WHITE, 90, 18)
        self._nav_texts.append(self._nav_dir_text)
        self._nav_dist_text = Text(panel, f, " ", "regular", 20, C_MUTED, 92, 76)
        self._nav_texts.append(self._nav_dist_text)

        # 3) 底部指南针刻度条（白底黑刻度，上下交替，超出边界自动裁剪）
        strip = lv.obj(page)
        strip.set_pos(NAV_STRIP_X, NAV_STRIP_Y)
        strip.set_size(NAV_STRIP_W, NAV_STRIP_H)
        strip.set_style_radius(0, 0)
        strip.set_style_bg_color(lv.color_hex(C_WHITE), 0)
        strip.set_style_bg_opa(lv.OPA.COVER, 0)
        strip.set_style_border_width(0, 0)
        strip.set_style_pad_all(0, 0)
        try:
            strip.set_style_clip_corner(True, 0)
        except Exception:
            pass
        self._no_scroll(strip)
        try:
            strip.remove_flag(lv.OBJ_FLAG_CLICKABLE)
        except Exception:
            pass

        for _ in range(15):
            t = lv.obj(strip)
            t.set_style_radius(0, 0)
            t.set_style_bg_color(lv.color_hex(0x111111), 0)
            t.set_style_bg_opa(lv.OPA.COVER, 0)
            t.set_style_border_width(0, 0)
            t.set_style_pad_all(0, 0)
            self._no_scroll(t)
            try:
                t.remove_flag(lv.OBJ_FLAG_CLICKABLE)
            except Exception:
                pass
            t.add_flag(lv.OBJ_FLAG.HIDDEN)
            self._nav_ticks.append(t)
        for _ in range(8):
            lab = Text(strip, f, " ", "regular", 18, 0x111111, 0, 0, bg=C_WHITE)
            lab.set_visible(False)
            self._nav_labels.append(lab)
            self._nav_texts.append(lab)

        # 目标方向：黄色竖线
        tl = lv.obj(strip)
        tl.set_size(4, 50)
        tl.set_pos(NAV_STRIP_W // 2 - 2, 8)
        tl.set_style_radius(0, 0)
        tl.set_style_bg_color(lv.color_hex(0xFFD400), 0)
        tl.set_style_bg_opa(lv.OPA.COVER, 0)
        tl.set_style_border_width(0, 0)
        tl.set_style_pad_all(0, 0)
        self._no_scroll(tl)
        try:
            tl.remove_flag(lv.OBJ_FLAG_CLICKABLE)
        except Exception:
            pass
        tl.add_flag(lv.OBJ_FLAG.HIDDEN)
        self._nav_target_line = tl

        # 中间刻度（贯穿整条刻度带，朝向对齐 ±5° 后变绿）
        ct = lv.obj(strip)
        ct.set_size(9, NAV_STRIP_H)
        ct.set_pos(NAV_STRIP_W // 2 - 5, 0)
        ct.set_style_radius(0, 0)
        ct.set_style_bg_color(lv.color_hex(0x111111), 0)
        ct.set_style_bg_opa(lv.OPA.COVER, 0)
        ct.set_style_border_width(0, 0)
        ct.set_style_pad_all(0, 0)
        self._no_scroll(ct)
        try:
            ct.remove_flag(lv.OBJ_FLAG_CLICKABLE)
        except Exception:
            pass
        self._nav_center_tick = ct

        # 4) 右上角：手电筒按钮（70x70 图标按钮；开=蓝底白图标，关=深色底白图标）
        self._load_flash_bufs()
        fbuf = bytearray(70 * 70 * 2)
        if self._flash_buf_off is not None:
            fbuf[:] = self._flash_buf_off
        self._flash_buf = fbuf
        fc = lv.canvas(page)
        fc.set_buffer(fbuf, 70, 70, lv.COLOR_FORMAT.RGB565)
        fc.set_pos(544, 20)
        try:
            fc.remove_flag(lv.OBJ_FLAG_SCROLLABLE)
        except Exception:
            pass
        fc.add_flag(lv.OBJ_FLAG.CLICKABLE)
        fc.add_event_cb(self._on_flash_click, lv.EVENT.CLICKED, None)
        self._flash_btn = fc
        self._flash_canvas = fc
        self._flash_on = False
        if HAS_MAIX:
            try:
                self._set_flash(False)
            except Exception:
                pass

        # 5) 障碍物提醒卡片（位于手电筒按钮左侧；仅检测到台阶/井盖时显示）
        card = lv.obj(page)
        card.set_pos(402, 20)
        card.set_size(136, 70)
        card.set_style_radius(0, 0)
        card.set_style_bg_color(lv.color_hex(0xD32F2F), 0)
        card.set_style_bg_opa(lv.OPA.COVER, 0)
        card.set_style_border_width(0, 0)
        card.set_style_pad_all(0, 0)
        self._no_scroll(card)
        try:
            card.remove_flag(lv.OBJ_FLAG.CLICKABLE)
        except Exception:
            pass
        ot = Text(card, f, "小心台阶", "medium", 30, C_WHITE, 0, 0, center=(68, 35), bg=0xD32F2F)
        card.add_flag(lv.OBJ_FLAG.HIDDEN)
        self._obs_card = card
        self._obs_text = ot
        self._obstacle_until = 0.0
        self._obs_frame = None
        self._obs_frame_t = 0.0

        # 重置导航进度状态
        self._press_start = None
        self._screen_latched = False
        self._touch_down = None
        self._touch_dragging = False
        self._touch_skip_fired = False
        self._spoken_key = None
        self._nav_steps = []
        self._step_idx = 0
        self._step_action = ""
        self._arrived = False
        self._last_bus_check = 0.0
        self._bus_checking = False
        self._bus_demo_done = False
        self._last_progress = 0.0
        self._dest = None
        try:
            loc = (place.get("location") or "").split(",")
            self._dest = (float(loc[1]), float(loc[0]))   # (lat, lng)
        except Exception:
            self._dest = None

        self._update_nav_ui()
        threading.Thread(target=self._plan_nav, args=(place,), daemon=True).start()
        self._start_obstacle_detector()

    def _plan_nav(self, place):
        """后台计算：当前位置 -> 目的地 的方位角、距离与步行路线步骤"""
        try:
            loc = (place.get("location") or "").split(",")
            lng = float(loc[0])
            lat = float(loc[1])
        except Exception:
            return
        # 当前位置：优先真实 GPS；无定位则锁定在青岛市纺织谷
        g = GPS_DEV
        if g is not None and g.valid and g.lat is not None and g.lon is not None:
            cur_lat, cur_lon = g.lat, g.lon
        else:
            cur_lat, cur_lon = QINGDAO_TEXTILE_VALLEY
        try:
            dist = _distance_m(cur_lat, cur_lon, lat, lng)
            bearing = _bearing_deg(cur_lat, cur_lon, lat, lng)
        except Exception:
            return
        self._sim_lat, self._sim_lon = cur_lat, cur_lon
        # 路线：公共交通（公交/地铁）+ 步行；无公交方案时退回步行路线
        city = place.get("cityname") or place.get("city") or SEARCH_CITY
        total, steps = amap_transit_plan(cur_lon, cur_lat, lng, lat, city)
        if not steps:
            total, steps = amap_walking_steps(cur_lon, cur_lat, lng, lat)
        if self.mode != "nav":
            return
        self._nav_steps = steps
        self._step_idx = 0
        destination_name = place_name(place)
        if steps and destination_name:
            self._speak("正在前往" + destination_name)
        self._nav_distance = total if (total and total > 0) else dist
        tb = bearing
        for st in steps:
            if st.get("kind") == "walk" and st.get("azimuth") is not None:
                tb = st["azimuth"]
                break
        self._target_bearing = tb
        first = steps[0] if steps else None
        self._step_action = first.get("action", "") if (first and first.get("kind") == "walk") else ""
        self._arrived = False
        # 初始朝向：目标方向偏右 40°，需向右转才能与目标方向对齐
        self._heading = (tb - 40.0) % 360.0
        self._spoken_key = None
        try:
            self._speak_step()
        except Exception:
            pass

    def _update_nav_progress(self):
        """根据 GPS 实时位置更新剩余距离、当前步骤与目标方向"""
        if self.mode != "nav" or self._dest is None:
            return
        g = GPS_DEV
        if g is not None and g.valid and g.lat is not None and g.lon is not None:
            cur_lat, cur_lon = g.lat, g.lon
        elif self._sim_lat is not None:
            cur_lat, cur_lon = self._sim_lat, self._sim_lon
        else:
            return
        dlat, dlng = self._dest
        dist = _distance_m(cur_lat, cur_lon, dlat, dlng)
        self._nav_distance = dist
        self._arrived = dist <= 15.0
        steps = self._nav_steps
        if steps:
            while self._step_idx < len(steps) - 1:
                st = steps[self._step_idx]
                if st.get("kind") == "bus":
                    tl = st.get("to_loc")
                    if tl and _distance_m(cur_lat, cur_lon, tl[0], tl[1]) < 20.0:
                        self._step_idx += 1
                    else:
                        break
                elif _distance_m(cur_lat, cur_lon, st["lat"], st["lng"]) < 12.0:
                    self._step_idx += 1
                else:
                    break
            st = steps[self._step_idx]
            if st.get("kind") == "bus":
                self._step_action = ""
            else:
                self._step_action = st.get("action", "")
                d_step = _distance_m(cur_lat, cur_lon, st["lat"], st["lng"])
                if not self._arrived:
                    if d_step > 8.0:
                        self._target_bearing = _bearing_deg(cur_lat, cur_lon, st["lat"], st["lng"])
                    else:
                        self._target_bearing = _bearing_deg(cur_lat, cur_lon, dlat, dlng)
        elif not self._arrived:
            self._target_bearing = _bearing_deg(cur_lat, cur_lon, dlat, dlng)
        try:
            self._speak_step()
        except Exception:
            pass

    def _skip_step(self):
        """长按屏幕：跳过当前路段（现场演示用）——直走→左右转→乘公交/地铁→…；最后一段再长按返回首页"""
        if self.mode not in ("nav", "bus"):
            return
        steps = self._nav_steps or []
        if self.mode == "bus":
            # 公交站台页：长按表示「继续导航」，回到当前路段
            self._resume_nav()
            return
        if not steps:
            return
        if self._step_idx < len(steps) - 1:
            self._step_idx += 1
            self._arrived = False
            self._update_nav_progress()
            self._update_nav_ui()
        else:
            if self._arrived:
                self._go_home()
            else:
                self._arrived = True
                self._update_nav_ui()

    def _resume_nav(self):
        """从公交站台页回到导航页（保留摄像头与导航状态）"""
        if self.mode != "bus":
            return
        self._clear_bus_page()
        self._press_start = None
        self.mode = "nav"
        if self._nav_page is not None:
            try:
                self._nav_page.remove_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self._update_nav_ui()

    def _set_nav_icon(self, key):
        if self._nav_icon_key == key or self._nav_icon_canvas is None:
            return
        fname = ("icon_%s.bin" % key) if key in ("bus", "metro") else ("arrow_%s.bin" % key)
        try:
            with open(os.path.join(HERE, "assets", fname), "rb") as fp:
                data = fp.read()
            self._nav_icon_buf[:] = data
            self._nav_icon_canvas.invalidate()
            self._nav_icon_key = key
        except Exception:
            pass

    def _update_nav_ui(self):
        if self._nav_page is None:
            return
        # 障碍物提醒卡片超时自动隐藏
        if self._obstacle_until and _time.time() > self._obstacle_until:
            self._obstacle_until = 0.0
            if self._obs_card is not None:
                try:
                    self._obs_card.add_flag(lv.OBJ_FLAG.HIDDEN)
                except Exception:
                    pass
        # 地铁/公交乘车段：关闭摄像头，显示居中乘车信息页
        st = self._cur_step()
        if (not self._arrived) and st is not None and st.get("kind") == "bus":
            self._show_transit(st)
            return
        if self._transit_page is not None:
            self._clear_transit_page()
        heading = self._heading
        # 刻度：每 15° 一个，30° 整数倍朝上、其余朝下（上下交替），只在刻度条边界内绘制
        base = int(round(heading / 15.0)) * 15
        ti = 0
        li = 0
        for k in range(-6, 7):
            deg = base + k * 15
            dd = ((deg - heading + 180.0) % 360.0) - 180.0
            x = NAV_STRIP_W / 2.0 + dd * NAV_PX_PER_DEG
            if x < 16 or x > NAV_STRIP_W - 16:
                continue
            degn = deg % 360
            major = (degn % 30 == 0)
            if ti < len(self._nav_ticks):
                t = self._nav_ticks[ti]
                ti += 1
                if major:
                    t.set_size(3, 20)
                    t.set_pos(int(round(x)) - 1, 33 - 20)
                else:
                    t.set_size(2, 12)
                    t.set_pos(int(round(x)) - 1, 33)
                t.remove_flag(lv.OBJ_FLAG.HIDDEN)
            if major and li < len(self._nav_labels):
                if degn % 90 == 0:
                    txt = {0: "北", 90: "东", 180: "南", 270: "西"}[degn]
                else:
                    txt = str(degn)
                lab = self._nav_labels[li]
                li += 1
                lab.set_text(txt)
                lab.move_to(int(round(x)) - text_px_width(txt, 18) // 2, 40)
                lab.set_visible(True)
        for i in range(ti, len(self._nav_ticks)):
            self._nav_ticks[i].add_flag(lv.OBJ_FLAG.HIDDEN)
        for i in range(li, len(self._nav_labels)):
            self._nav_labels[i].set_visible(False)

        if self._target_bearing is None:
            self._set_nav_icon("up")
            if self._nav_dir_text.get_text() != "正在规划路线…":
                self._nav_dir_text.set_text("正在规划路线…")
            return
        delta = ((self._target_bearing - heading + 180.0) % 360.0) - 180.0
        aligned = self._arrived or abs(delta) <= NAV_ALIGN_DEG
        # 黄色竖线标注实际目标方向
        if self._arrived:
            tx = NAV_STRIP_W / 2.0
        else:
            tx = NAV_STRIP_W / 2.0 + delta * NAV_PX_PER_DEG
        if 10 <= tx <= NAV_STRIP_W - 10:
            self._nav_target_line.set_pos(int(round(tx)) - 2, 8)
            self._nav_target_line.remove_flag(lv.OBJ_FLAG.HIDDEN)
        else:
            self._nav_target_line.add_flag(lv.OBJ_FLAG.HIDDEN)
        # 对齐（误差 ±5°）后中间刻度变绿
        try:
            self._nav_center_tick.set_style_bg_color(lv.color_hex(0x1DB954 if aligned else 0x111111), 0)
        except Exception:
            pass
        # 左上角：向哪边走
        if self._arrived:
            key, txt = "up", "已到达目的地"
        elif aligned:
            key, txt = "up", "直行"
        elif abs(delta) > 135:
            key, txt = "uturn", "请掉头"
        elif delta > 0:
            key = "right"
            txt = "向右转" if delta > 45 else "稍向右转"
        else:
            key = "left"
            txt = "向左转" if delta < -45 else "稍向左转"
        self._set_nav_icon(key)
        if self._nav_dir_text.get_text() != txt:
            self._nav_dir_text.set_text(txt)
        if self._arrived:
            dtxt = "您已到达目的地附近"
        elif self._nav_distance is not None:
            dtxt = format_distance_meters(self._nav_distance)
            landmark = destination_prompt(self.selected_place)
            if landmark:
                dtxt += " · " + landmark
            act = self._step_action or ""
            if act in ("左转", "右转", "掉头", "左转调头", "右转调头"):
                dtxt += " · 前方" + act
        else:
            dtxt = ""
        if self._nav_dist_text is not None and dtxt and self._nav_dist_text.get_text() != dtxt:
            self._nav_dist_text.set_text(dtxt)

    @staticmethod
    def _estimate_shift(prev, cur, max_shift=14):
        """帧间水平位移估计（下采样灰度图，返回像素位移；0 表示无有效结果）"""
        import numpy as np
        h, w = cur.shape
        best_s = 0
        best_d = None
        second = None
        for s in range(-max_shift, max_shift + 1):
            if s > 0:
                a = cur[:, :w - s]
                b = prev[:, s:]
            elif s < 0:
                a = cur[:, -s:]
                b = prev[:, :w + s]
            else:
                a = cur
                b = prev
            d = float(np.abs(a - b).mean())
            if best_d is None or d < best_d:
                second = best_d
                best_d = d
                best_s = s
            elif second is None or d < second:
                second = d
        if best_d is None or best_d > 16.0:
            return 0.0
        if second is not None and best_d > second * 0.97:
            return 0.0
        return float(best_s)

    def _poll_touch(self):
        """触摸状态轮询（板端，状态来自 TouchProxy，由 LVGL 输入驱动统一采样）：
        - 导航页左右滑动：替代指南针调整朝向；
        - 长按 1.2 秒跳过当前路段由整屏 PRESSED 事件 + _on_pulse 触发，这里只在松手时复位。
        """
        ts = self._ts
        if ts is None:
            return
        try:
            if hasattr(ts, "pressed"):
                pressed = bool(ts.pressed)
                x = int(ts.x)
            else:
                r = ts.read()
                x, pressed = int(r[0]), bool(r[2])
        except Exception:
            return
        now = _time.time()
        if pressed:
            if self._touch_down is None:
                self._touch_down = now
                self._touch_start_x = x
                self._touch_last_x = x
                self._touch_dragging = False
            else:
                if abs(x - self._touch_start_x) > 18:
                    self._touch_dragging = True
                    # 发生滑动：取消长按判定，避免滑动调朝向时误跳过路段
                    self._press_start = None
                if self._touch_dragging and self.mode == "nav":
                    dx = x - self._touch_last_x
                    if dx:
                        st = self._cur_step()
                        if st is None or st.get("kind") != "bus":
                            # 手指向左滑（dx<0）→ 朝向增大，刻度向左滚动
                            self._heading = (self._heading + (-dx) * NAV_SWIPE_DEG_PER_PX) % 360.0
                            self._update_nav_ui()
                self._touch_last_x = x
        else:
            self._touch_down = None
            self._touch_dragging = False
            # 松手：清除按住状态与长按锁存，下一次按下才能再次触发长按
            if self.mode in ("nav", "bus"):
                self._press_start = None
                self._screen_latched = False

    def nav_step(self):
        """设备端导航循环：摄像头实时画面 + 光流估算转向 + 指南针 UI + 触摸（滑动调朝向/长按跳过）"""
        if self._nav_page is None:
            return
        self._poll_touch()
        if self.mode == "bus":
            lv.timer_handler()
            return
        # 地铁/公交乘车段：摄像头已关闭，只更新进度/乘车页
        st = self._cur_step()
        if (not self._arrived) and st is not None and st.get("kind") == "bus":
            now = _time.time()
            if now - self._last_progress > 1.0:
                self._last_progress = now
                self._update_nav_progress()
            self._update_nav_ui()
            lv.timer_handler()
            return
        if self._cam is None:
            if self._nav_cam_fail:
                lv.timer_handler()
                return
            try:
                from maix import camera
                self._cam = camera.Camera(W, H)
                if not self._nav_busy:
                    _write_busy()
                    self._nav_busy = True
            except Exception:
                self._nav_cam_fail = True
                lv.timer_handler()
                return
        try:
            im = self._cam.read()
        except Exception:
            im = None
        if im is not None:
            try:
                import numpy as np
                raw = im.to_bytes()
                rgb = np.frombuffer(raw, dtype=np.uint8).reshape(H, W, 3)
                r = rgb[:, :, 0].astype(np.uint16)
                g = rgb[:, :, 1].astype(np.uint16)
                b = rgb[:, :, 2].astype(np.uint16)
                v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                self._nav_cam_buf[:] = v.astype("<u2").tobytes()
                self._nav_cam_canvas.invalidate()
                # 下采样 128x96 灰度，估计帧间水平位移（设备右转 -> 画面内容左移 -> 位移为正）
                gray = rgb.reshape(96, 5, 128, 5, 3).mean(axis=(1, 3)).astype(np.float32)
                if self._prev_gray is not None and self._target_bearing is not None:
                    shift = self._estimate_shift(self._prev_gray, gray)
                    if shift:
                        self._heading = (self._heading + shift * (NAV_CAM_FOV / 128.0)) % 360.0
                self._prev_gray = gray
            except Exception:
                pass
        now = _time.time()
        # 障碍物检测：约每 0.8 秒保存一帧 JPEG 供 MiniCPM-o 5 分析
        if im is not None and now - self._obs_frame_t > 0.8:
            try:
                self._obs_frame = im.to_jpeg(90).to_bytes()
                self._obs_frame_t = now
            except Exception:
                pass
        if self._obs_det is None:
            self._start_obstacle_detector()
        if now - self._last_progress > 1.0:
            self._last_progress = now
            self._update_nav_progress()
            # 到达公交站台检测：GPS 位置 40 米内有公交站 -> 切到公交信息页
            g = GPS_DEV
            if (not self._arrived and not self._bus_checking and g is not None and g.valid
                    and g.lat is not None and now - self._last_bus_check > 4.0):
                self._last_bus_check = now
                self._bus_checking = True
                threading.Thread(target=self._check_bus_stop, args=(g.lat, g.lon), daemon=True).start()
        self._update_nav_ui()
        lv.timer_handler()

    # ---- 公交站台信息页（到达公交站台时显示，横向电子站牌风格） ----
    def _clear_bus_page(self):
        if self._bus_page is not None:
            try:
                lv.obj.delete(self._bus_page)
            except Exception:
                pass
            self._bus_page = None
        for t in self._bus_texts:
            try:
                self.fonts.widgets.remove(t)
            except Exception:
                pass
        self._bus_texts = []

    def _check_bus_stop(self, lat, lon):
        """后台检测：GPS 位置 40 米内是否有公交站，有则拉取线路信息并通知 UI"""
        try:
            stops = amap_nearby_bus_stops(lat, lon, radius=60, limit=5)
            nearest = None
            for s in stops:
                if s["distance"] <= 40 and (nearest is None or s["distance"] < nearest["distance"]):
                    nearest = s
            if nearest is not None and self.mode == "nav":
                lines = []
                for name in nearest["lines"][:5]:
                    if "停运" in name:
                        continue
                    lines.append({
                        "name": name,
                        "direction": amap_bus_line_direction(name),
                        "eta": _bus_eta_minutes(name),
                    })
                if lines:
                    self._post_voice({"type": "bus", "stop": {
                        "name": nearest["name"],
                        "distance": nearest["distance"],
                        "lines": lines,
                    }})
        except Exception:
            pass
        self._bus_checking = False

    def _show_bus(self, stop):
        """公交站台信息页：站名 + 经过线路 + 开往方向 + 参考到站时间"""
        if self.mode != "nav":
            return
        self.mode = "bus"
        self._clear_places_page()
        self._clear_bus_page()
        # 导航页先隐藏（保留摄像头与导航状态，长按继续时恢复）
        if self._nav_page is not None:
            try:
                self._nav_page.add_flag(lv.OBJ_FLAG.HIDDEN)
            except Exception:
                pass
        self.txt_said.set_visible(False)
        self.txt_reply.set_visible(False)
        self.txt_prompt.set_visible(False)
        try:
            self.ring_small.add_flag(lv.OBJ_FLAG.HIDDEN)
        except Exception:
            pass
        self.tap_layer.add_flag(lv.OBJ_FLAG.HIDDEN)

        page = lv.obj(self.scr)
        page.set_pos(0, 0)
        page.set_size(W, H)
        page.set_style_bg_color(lv.color_hex(C_BLACK), 0)
        page.set_style_bg_opa(lv.OPA.COVER, 0)
        page.set_style_border_width(0, 0)
        page.set_style_pad_all(0, 0)
        self._no_scroll(page)
        self._bind_screen_press(page)
        self._bus_page = page
        self._press_start = None
        self._screen_latched = False
        self._touch_down = None
        self._touch_dragging = False
        self._touch_skip_fired = False
        f = self.fonts

        # 顶部：站名 + 「公交站」徽标 + 距离/线路数 + 当前时间 + 返回提示
        raw_name = stop.get("name", "公交站")
        title = raw_name.replace("(公交站)", "").replace("（公交站）", "").replace("公交站", "").strip() or raw_name
        self._bus_texts.append(Text(page, f, title, "medium", 34, C_WHITE, 40, 24))
        badge = lv.obj(page)
        badge.set_pos(min(560, 40 + text_px_width(title, 34) + 14), 28)
        badge.set_size(78, 30)
        badge.set_style_radius(0, 0)
        badge.set_style_bg_color(lv.color_hex(C_AMBER), 0)
        badge.set_style_bg_opa(lv.OPA.COVER, 0)
        badge.set_style_border_width(0, 0)
        badge.set_style_pad_all(0, 0)
        self._no_scroll(badge)
        try:
            badge.remove_flag(lv.OBJ_FLAG_CLICKABLE)
        except Exception:
            pass
        self._bus_texts.append(Text(badge, f, "公交站", "regular", 18, C_BLACK, 0, 0, center=(39, 15), bg=C_AMBER))

        sub = "距您 %d 米 · 共 %d 条线路" % (int(stop.get("distance", 0)), len(stop.get("lines", [])))
        self._bus_texts.append(Text(page, f, sub, "regular", 20, C_MUTED, 40, 74))

        now = datetime.datetime.now()
        self._bus_texts.append(Text(page, f, "%02d : %02d" % (now.hour, now.minute), "regular", 28, C_AMBER, 508, 26))

        # 线路列表：线路名 | 开往方向 | 参考到站时间
        lines = stop.get("lines", [])[:5]
        for i, ln in enumerate(lines):
            row = lv.obj(page)
            row.set_pos(40, 116 + i * 68)
            row.set_size(W - 80, 58)
            row.set_style_radius(0, 0)
            row.set_style_bg_color(lv.color_hex(0x101010), 0)
            row.set_style_bg_opa(lv.OPA.COVER, 0)
            eta = ln.get("eta", 8)
            soon = eta <= 1
            row.set_style_border_width(2, 0)
            row.set_style_border_color(lv.color_hex(C_AMBER if soon else 0x3A3A3A), 0)
            row.set_style_border_opa(lv.OPA.COVER, 0)
            row.set_style_pad_all(0, 0)
            self._no_scroll(row)
            try:
                row.remove_flag(lv.OBJ_FLAG_CLICKABLE)
            except Exception:
                pass
            name = ln.get("name", "")
            if len(name) > 5:
                name = name[:5] + "…"
            self._bus_texts.append(Text(row, f, name, "medium", 26, C_AMBER, 20, 14))
            direction = ln.get("direction", "") or ""
            if direction:
                if len(direction) > 10:
                    direction = direction[:10] + "…"
                self._bus_texts.append(Text(row, f, direction, "regular", 20, C_WHITE, 176, 18))
            etatxt = "即将到站" if soon else "约 %d 分钟" % eta
            wpx = text_px_width(etatxt, 24)
            self._bus_texts.append(Text(row, f, etatxt, "medium" if soon else "regular", 24,
                                        C_AMBER if soon else C_WHITE, W - 80 - 24 - wpx, 15))

        self._bus_texts.append(Text(page, f, "到站时间按发车间隔估算，仅供参考", "regular", 16, 0x666666, 40, 452))
        # 按 ERD Bus_Information 上报各线路参考到站信息（供其他模块读取）
        if erd is not None:
            try:
                for ln in lines:
                    eta = ln.get("eta", 8)
                    _erd_publish(erd.bus_information(
                        erd.new_trace_id("rec_trip"), remain_stops=-1,
                        remain_mins=eta, next_interval_mins=eta))
            except Exception:
                pass
        self._speak("已到达公交站台，请在站台候车")

    def _on_voice_poll(self, timer=None):
        if self.mode == "home":
            return
        msgs = []
        with self._voice_lock:
            if self._voice_q:
                msgs = list(self._voice_q)
                self._voice_q.clear()
        for m in msgs:
            if "session" in m and m["session"] != self._session_id:
                continue
            if "trace" in m and m["trace"] != self._nav_trace:
                continue
            t = m.get("type")
            if t == "call":
                self._bus.publish(m["call"])
            elif t == "text":
                self.mode = "result"
                said = m.get("text", "")
                self.txt_said.set_text(wrap_text(said, 13))
                self.txt_said.set_visible(True)
                self.txt_prompt.set_text("长按屏幕返回")
                self.txt_prompt.set_visible(True)
                try:
                    self.ring_small.remove_flag(lv.OBJ_FLAG.HIDDEN)
                except Exception:
                    pass
            elif t == "processing":
                # 松手/静音收尾：进入转写与检索阶段
                if self.mode == "listening":
                    self.txt_prompt.set_text("请稍候")
            elif t == "places":
                if len(m["places"]) == 1:
                    self._places_list = m["places"]
                    self._navigate_to(0)
                    continue
                # 橙色回复「已为您查找到N个地点」：隐藏下方图标与“长按屏幕返回”，2 秒后切到地点列表页
                self.mode = "result"
                self.txt_reply.set_text(m.get("text", ""))
                self.txt_reply.set_visible(True)
                self.txt_prompt.set_visible(False)
                try:
                    self.ring_small.add_flag(lv.OBJ_FLAG.HIDDEN)
                except Exception:
                    pass
                self._places_list = m.get("places") or []
                self._pending_places = self._places_list
                self._switch_at = _time.time() + PLACE_SWITCH_DELAY
                self._speak(m.get("text", ""))
            elif t == "reply":
                reply = m.get("text", "")
                self.ring_small.add_flag(lv.OBJ_FLAG.HIDDEN)
                self.txt_reply.set_text(wrap_text(reply, 16))
                self.txt_reply.set_visible(True)
                self._speak(reply, private=m.get("private", False))
            elif t == "bus":
                if self.mode == "nav":
                    self._show_bus(m.get("stop") or {})
            elif t == "obstacle":
                if self.mode == "nav" and self._nav_page is not None:
                    kind = m.get("kind")
                    if kind in ("steps", "manhole"):
                        label = "小心井盖" if kind == "manhole" else "小心台阶"
                        say = "请小心井盖" if kind == "manhole" else "请小心台阶"
                        if self._obs_text is not None:
                            self._obs_text.set_text(label)
                        if self._obs_card is not None:
                            try:
                                self._obs_card.remove_flag(lv.OBJ_FLAG.HIDDEN)
                            except Exception:
                                pass
                        self._obstacle_until = _time.time() + 4.0
                        self._speak(say)
                        if erd is not None:
                            try:
                                _erd_publish(erd.obstacle_alert(
                                    "manhole" if kind == "manhole" else "steps", say,
                                    risk_level=erd.RISK_HIGH, distance_m=-1,
                                    zone=erd.ZONE_CENTER, command=erd.CMD_STOP))
                            except Exception:
                                pass
            elif t == "error":
                self.mode = "result"
                self.txt_said.set_text(wrap_text(m.get("text", ""), 13))
                self.txt_said.set_visible(True)
                self.txt_prompt.set_text("长按屏幕返回")
                self.txt_prompt.set_visible(True)
                self._speak(m.get("text", ""))
                try:
                    self.ring_small.remove_flag(lv.OBJ_FLAG.HIDDEN)
                except Exception:
                    pass

    def cleanup(self):
        self.weather.stop()
        if self._voice is not None:
            try:
                self._voice.stop_flag.set()
            except Exception:
                pass
        try:
            self._clear_nav_page()
        except Exception:
            pass
        try:
            self._clear_bus_page()
        except Exception:
            pass
        if GPS_DEV is not None:
            try:
                GPS_DEV.stop()
            except Exception:
                pass
        for t in self._timers:
            try:
                t.delete()
            except Exception:
                pass
        self._timers.clear()
        try:
            lv.obj.delete(self.scr)
        except Exception:
            pass
        self.fonts.close()
        self._keep.clear()


def main():
    disp = ts = proxy = None
    if HAS_MAIX:
        disp = display.Display()
        ts = touchscreen.TouchScreen()
        proxy = TouchProxy(ts)
        lv.init(disp, proxy)
    else:
        lv.init(W, H)

    ui = CareStarUI()
    if HAS_MAIX and proxy is not None:
        ui._ts = proxy
    global GPS_DEV, TTS_DEV
    if HAS_MAIX:
        try:
            GPS_DEV = GPS()
            GPS_DEV.start()
        except Exception:
            GPS_DEV = None
        try:
            TTS_DEV = TTS()          # 后台加载 MeloTTS（约 10 秒），就绪后播报
        except Exception:
            TTS_DEV = None
    preview_sec = float(os.environ.get("CARESTAR_PREVIEW_SEC", "0") or 0)
    shot_path = os.environ.get("CARESTAR_SHOT", "")
    shot_sec = float(os.environ.get("CARESTAR_SHOT_SEC", "2.5") or 2.5)
    auto_long = float(os.environ.get("CARESTAR_AUTO_LONG", "0") or 0)
    long_done = False
    t0 = _time.time()
    try:
        while True:
            if HAS_MAIX and mapp.need_exit():
                break
            el = _time.time() - t0
            if auto_long and not long_done and el > auto_long:
                long_done = True
                ui._start_voice_listen()
            if preview_sec and el > preview_sec:
                break
            if shot_path and HAS_MAIX and el > shot_sec:
                try:
                    from maix import image as _mimg
                    drv = lv._display_driver
                    _im = _mimg.from_bytes(drv.width, drv.height, _mimg.Format.FMT_BGRA8888,
                                           bytes(drv._buffer), True)
                    _im.save(shot_path)
                    print("shot saved", shot_path, flush=True)
                except Exception as _e:
                    print("shot failed:", repr(_e), flush=True)
                break
            if HAS_MAIX and ui.mode in ("nav", "bus"):
                ui.nav_step()
            else:
                lv.timer_handler()
                _time.sleep(0.008)
    except KeyboardInterrupt:
        pass
    finally:
        ui.cleanup()
        lv.deinit()
        if HAS_MAIX:
            try:
                ts.close()
            except Exception:
                pass
            try:
                disp.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
