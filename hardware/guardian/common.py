"""Shared wire formats and bounded HTTP requests for the edge runtime."""

import hashlib
import hmac
import json
import math
from time import time_ns
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def now_ms() -> int:
    return time_ns() // 1_000_000


def distance_m(a, b):
    lat1, lat2 = map(math.radians, (a["lat"], b["lat"]))
    delta_lat = lat2 - lat1
    delta_lon = math.radians(b["lon"] - a["lon"])
    x = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    return 12_742_000 * math.asin(math.sqrt(min(1, x)))


def coordinates(value):
    if not isinstance(value, dict):
        raise ValueError("缺少 WGS84 坐标")
    lat, lon = value.get("lat"), value.get("lon")
    if type(lat) not in (float, int) or type(lon) not in (float, int) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError("无效的 WGS84 坐标")
    return {"lat": lat, "lon": lon}


def stable_id(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, payload=None, token="", timeout=3, *, raw=False, method=None, maximum=8 * 1024 * 1024):
    parts = urlsplit(url)
    if parts.username or parts.password or not (
        parts.scheme == "https" or parts.scheme == "http" and parts.hostname in ("127.0.0.1", "::1", "localhost")
    ):
        raise ValueError("远程服务地址需要使用 HTTPS")
    headers = {"Accept": "audio/wav" if raw else "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
        headers["Content-Type"] = "application/json"
    req = Request(url, data=body, headers=headers, method=method)
    with build_opener(NoRedirect).open(req, timeout=timeout) as response:
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("服务响应超过限制")
    return data if raw else json.loads(data) if data else None
