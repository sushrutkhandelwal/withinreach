"""Place lookup (Nominatim) and drive times (OSRM). Both are free public services with no key."""

import math
import re
import time

from curl_cffi import requests

from .cache import Cache

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OSRM = "https://router.project-osrm.org/table/v1/driving/"
UA = {"User-Agent": "withinreach-local/0.1"}
OSRM_BATCH = 99  # the public server accepts 100 coordinates per call, one is the origin
CRUISE_KMH = 90  # upper bound on straight-line speed, used only to size the search box


class GeoError(RuntimeError):
    pass


def haversine_km(a, b) -> float:
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(h))


def parse_latlng(text: str):
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", text)
    if not m:
        return None
    lat, lng = float(m[1]), float(m[2])
    return (lat, lng) if abs(lat) <= 90 and abs(lng) <= 180 else None


def snap(point):
    """Round to ~1 km. Airbnb blurs listing locations by about that much anyway."""
    return (round(point[0], 2), round(point[1], 2))


class Geo:
    def __init__(self, cache: Cache, pause: float = 1.0):
        self.cache = cache
        self.pause = pause

    def _get(self, url, **kwargs):
        error = None
        for attempt in range(3):
            if attempt:
                time.sleep(3 * attempt)
            try:
                r = requests.get(url, headers=UA, timeout=30, **kwargs)
                if r.status_code == 200:
                    return r.json()
                error = f"HTTP {r.status_code}"
            except requests.exceptions.RequestException as e:
                error = type(e).__name__
        raise GeoError(error)

    def locate(self, text: str) -> dict:
        point = parse_latlng(text)
        if point:
            return {"name": text.strip(), "lat": point[0], "lng": point[1]}
        key = f"place:{text.strip().lower()}"
        hit = self.cache.get(key)
        if hit:
            return hit
        try:
            rows = self._get(NOMINATIM, params={"q": text, "format": "json", "limit": 1})
        except GeoError as e:
            raise GeoError(f"Could not look up “{text}” ({e}). Try again, or enter lat,lng.") from e
        if not rows:
            raise GeoError(f"No place found for “{text}”. Try adding the state or country.")
        place = {
            "name": rows[0]["display_name"],
            "lat": float(rows[0]["lat"]),
            "lng": float(rows[0]["lon"]),
        }
        self.cache.put(key, place)
        return place

    def drive_minutes(self, origin, points, on_batch=None) -> dict:
        """Traffic-free minutes from origin to each point, keyed by snap(point). None = no road."""
        origin = (round(origin[0], 4), round(origin[1], 4))
        prefix = f"drive:{origin[0]},{origin[1]}:"
        out, todo = {}, []
        for p in dict.fromkeys(snap(p) for p in points):
            hit = self.cache.get(f"{prefix}{p[0]},{p[1]}")
            if hit is None:
                todo.append(p)
            else:
                out[p] = hit["min"]
        for i in range(0, len(todo), OSRM_BATCH):
            if on_batch:
                on_batch()
            batch = todo[i : i + OSRM_BATCH]
            coords = ";".join(f"{lng},{lat}" for lat, lng in [origin, *batch])
            try:
                data = self._get(OSRM + coords, params={"sources": 0, "annotations": "duration"})
            except GeoError as e:
                raise GeoError(f"The drive-time service is not responding ({e}). Try again shortly.") from e
            minutes = [None if s is None else s / 60 for s in data["durations"][0][1:]]
            out.update(zip(batch, minutes))
            self.cache.put_many(
                {f"{prefix}{p[0]},{p[1]}": {"min": m} for p, m in zip(batch, minutes)}
            )
            time.sleep(self.pause)
        return out
