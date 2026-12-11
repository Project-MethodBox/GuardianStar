"""GTFS static and GTFS-Realtime TripUpdates provider, independent of navigation."""

from collections import defaultdict
import csv
from io import TextIOWrapper
import math
from urllib.request import Request, build_opener
from time import time
from urllib.parse import urlsplit
from zipfile import ZipFile

from .common import NoRedirect, coordinates, distance_m


def table(archive, name):
    with archive.open(name + ".txt") as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source)


def line_code(value):
    return value.strip().casefold().removesuffix("路")


class Gtfs:
    def __init__(self, config, token):
        self.config = config
        self.token = token
        with ZipFile(config["gtfs_static_zip"]) as archive:
            self.routes = {
                row["route_id"]: row.get("route_short_name") or row.get("route_long_name") or row["route_id"]
                for row in table(archive, "routes")
            }
            self.trips = {row["trip_id"]: row for row in table(archive, "trips")}
            self.stops = {}
            for row in table(archive, "stops"):
                try:
                    self.stops[row["stop_id"]] = (row["stop_name"], coordinates({
                        "lat": float(row["stop_lat"]), "lon": float(row["stop_lon"]),
                    }))
                except ValueError:
                    pass
            self.schedule = defaultdict(dict)
            for row in table(archive, "stop_times"):
                self.schedule[row["trip_id"]][int(row["stop_sequence"])] = row["stop_id"]
            self.sequences = {name: sorted(stops) for name, stops in self.schedule.items()}

    def _feed(self, url):
        from google.transit import gtfs_realtime_pb2

        endpoint = urlsplit(url)
        if endpoint.scheme != "https" and not (endpoint.scheme == "http" and endpoint.hostname in ("127.0.0.1", "localhost")):
            raise ValueError("公交数据源需要 HTTPS")
        headers = {"Accept": "application/x-protobuf"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        with build_opener(NoRedirect).open(Request(url, headers=headers), timeout=3) as response:
            blob = response.read(8 * 1024 * 1024 + 1)
        try:
            if len(blob) > 8 * 1024 * 1024:
                raise ValueError("公交数据超过限制")
            feed = gtfs_realtime_pb2.FeedMessage.FromString(blob)
            if not feed.IsInitialized() or not feed.header.HasField("timestamp"):
                raise ValueError("公交实时数据缺少时间戳")
        except Exception as error:
            raise ValueError("无法解析 GTFS-Realtime feed") from error
        now = int(time())
        if not -30 <= now - feed.header.timestamp <= self.config.get("gtfs_max_age_seconds", 90):
            raise ValueError("公交实时数据已过期")
        return feed

    def lookup(self, slots, position):
        now = int(time())
        feed = self._feed(self.config["gtfs_realtime_url"])
        vehicle_positions = {
            item.vehicle.trip.trip_id: item.vehicle.current_stop_sequence
            for item in feed.entity if item.HasField("vehicle") and item.vehicle.HasField("current_stop_sequence")
        }
        predictions = defaultdict(list)
        for item in feed.entity:
            if not item.HasField("trip_update"):
                continue
            trip = item.trip_update
            detail = self.trips.get(trip.trip.trip_id)
            if not detail or trip.trip.schedule_relationship not in (trip.trip.SCHEDULED, trip.trip.UNSCHEDULED):
                continue
            route = self.routes.get(detail["route_id"], "")
            if line_code(route) != line_code(slots["line_name"]):
                continue
            sequences = self.sequences.get(trip.trip.trip_id, [])
            schedule = self.schedule.get(trip.trip.trip_id, {})
            current = vehicle_positions.get(trip.trip.trip_id)
            for stop in trip.stop_time_update:
                if stop.schedule_relationship in (stop.SKIPPED, stop.NO_DATA):
                    continue
                stop_id = stop.stop_id or schedule.get(stop.stop_sequence)
                if stop_id not in self.stops:
                    continue
                station, fix = self.stops[stop_id]
                if slots.get("station_name") and station != slots["station_name"]:
                    continue
                if not slots.get("station_name") and (not position or distance_m(position, fix) > 100):
                    continue
                direction = detail.get("trip_headsign") or route
                if slots.get("direction") and direction != slots["direction"]:
                    continue
                eta = stop.arrival.time if stop.arrival.HasField("time") else stop.departure.time
                if eta < now:
                    continue
                sequence = stop.stop_sequence if stop.HasField("stop_sequence") else None
                remaining = None
                if current in sequences and sequence in sequences:
                    index_delta = sequences.index(sequence) - sequences.index(current)
                    if index_delta < 0:
                        continue
                    remaining = index_delta
                predictions[(stop_id, direction)].append((eta, remaining))
        output = []
        for (stop_id, direction), predictions_at_stop in predictions.items():
            order = sorted(predictions_at_stop, key=lambda value: value[0])
            station, fix = self.stops[stop_id]
            eta, remain = order[0]
            output.append({"station_name": station, "position": fix, "direction": direction,
                           "remain_mins": math.ceil((eta - now) / 60), "remain_stops": remain,
                           "next_interval_mins": math.ceil((order[1][0] - eta) / 60) if len(order) > 1 else None})
        return output
