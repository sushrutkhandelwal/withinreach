"""The scan: cover every reachable map area, find listings, measure drives, check reviews."""

import threading
import time
from collections import deque
from datetime import date, timedelta
from statistics import quantiles

from .airbnb import PAGE_CAP, Airbnb, AirbnbError, Blocked
from .geo import CRUISE_KMH, Geo, GeoError, haversine_km, snap
from .score import by_value, reliability, scan_reviews

TILE = 0.5  # degrees, about 55 km
MIN_TILE = 0.13  # below this, crowded tiles are narrowed by price instead of area
MAX_DATES = 8
FLEX_TOWNS = 10
FLEX_PAGES = 2


class Cancelled(Exception):
    pass


def flexible_dates(start: date, end: date, nights: int, weekends: bool) -> tuple[list, int]:
    """Candidate stays inside [start, end], at most MAX_DATES spread evenly. Also returns how many fit."""
    last = end - timedelta(days=nights)
    days = [start + timedelta(days=i) for i in range((last - start).days + 1)]
    if weekends:
        days = [d for d in days if d.weekday() == 4]
    found = len(days)
    if found > MAX_DATES:
        days = [days[round(i * (found - 1) / (MAX_DATES - 1))] for i in range(MAX_DATES)]
    return [(d.isoformat(), (d + timedelta(days=nights)).isoformat()) for d in days], found


def short_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b}"


def sample_points(tile):
    """A 3x3 spread inside the tile. The tile is worth searching if any of them is in reach."""
    s, w, n, e = tile
    return [(s + (n - s) * i / 6, w + (e - w) * j / 6) for i in (1, 3, 5) for j in (1, 3, 5)]


def split(tile):
    s, w, n, e = tile
    y, x = (s + n) / 2, (w + e) / 2
    return [(s, w, y, x), (s, x, y, e), (y, w, n, x), (y, x, n, e)]


class Scan:
    def __init__(self, params: dict, airbnb: Airbnb, geo: Geo):
        self.p = params
        self.airbnb = airbnb
        self.geo = geo
        self.cancel = threading.Event()
        self.listings: dict[str, dict] = {}
        self.warnings: list[str] = []
        self.status = {"state": "running", "step": "Starting", "done": 0, "total": 0, "found": 0}
        self.started = time.time()
        self.result = None
        self._price_capped = 0

    # -- plumbing --------------------------------------------------------------------------

    def _step(self, text, done=0, total=0):
        if self.cancel.is_set():
            raise Cancelled
        self.status.update(step=text, done=done, total=total, found=len(self.listings))

    def _warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def _in_reach(self, minutes, slack=0.0) -> bool:
        if minutes is None:
            return False
        hours = minutes * self.buffer / 60
        return self.p["min_hours"] - slack <= hours <= self.p["max_hours"] + slack

    def _search(self, box, dates, price_max, page=0, cursor=""):
        if self.cancel.is_set():
            raise Cancelled
        p = self.p
        found = self.airbnb.search(
            box, *dates, adults=p["adults"], children=p["children"], price_max=price_max,
            place_type=p["place_type"], free_cancel=p["free_cancel_only"],
            breakfast=p["meals"], page=page, cursor=cursor,
        )
        for row in found["listings"]:
            known = self.listings.setdefault(row["id"], {**row, "prices": {}})
            known["prices"][dates[0]] = {
                "check_in": dates[0], "check_out": dates[1], "total": row["total"],
                "original_total": row["original_total"], "free_cancel": row["free_cancel"],
            }
        self.status["found"] = len(self.listings)
        return found

    # -- stages ----------------------------------------------------------------------------

    def _tiles(self):
        lat, lng = self.origin
        reach_km = self.p["max_hours"] / self.buffer * CRUISE_KMH
        dlat = reach_km / 111
        dlng = dlat / max(0.2, abs(haversine_km((lat, lng), (lat, lng + 1)) / 111.2))
        ny, nx = (max(1, round(2 * d / TILE + 0.5)) for d in (dlat, dlng))
        tiles = []
        for i in range(ny):
            for j in range(nx):
                s, w = lat - ny * TILE / 2 + i * TILE, lng - nx * TILE / 2 + j * TILE
                tiles.append((s, w, s + TILE, w + TILE))
        return self._reachable(tiles, "Mapping what is within reach")

    def _reachable(self, tiles, label=None):
        points = [p for t in tiles for p in sample_points(t)]
        calls = iter(range(1, 10_000))
        total = len(points) // 99 + 1
        minutes = self.geo.drive_minutes(
            self.origin, points,
            on_batch=(lambda: self._step(label, next(calls), total)) if label else None,
        )
        return [
            t for t in tiles
            if any(self._in_reach(minutes.get(snap(p)), slack=0.25) for p in sample_points(t))
        ]

    def _sweep(self, dates):
        """Cover every reachable tile, splitting crowded ones so nothing is silently cut off."""
        pending = deque(self._tiles())
        if not pending:
            raise GeoError("Nothing is reachable by road within those drive times.")
        budget = self.airbnb.requests + self.p["max_requests"]
        done = 0
        while pending:
            if self.airbnb.requests >= budget:
                self._warn(
                    f"Stopped at the limit of {self.p['max_requests']} Airbnb requests with "
                    f"{len(pending)} map areas left. Run it again to continue from here."
                )
                return
            tile = pending.popleft()
            self._step("Searching map areas", done, done + len(pending) + 1)
            first = self._search(tile, dates, self.p["max_price"])
            done += 1
            if len(first["cursors"]) >= PAGE_CAP:
                if tile[2] - tile[0] > MIN_TILE:
                    pending.extend(self._reachable(split(tile)))
                    continue
                cap = self.p["max_price"]
                nightly = sorted(r["total"] / self.p["nights"] for r in first["listings"])
                cap = cap or round(nightly[len(nightly) // 2] * 1.5) if nightly else cap
                for _ in range(4):
                    cap = round(cap * 0.65)
                    first = self._search(tile, dates, cap)
                    if len(first["cursors"]) < PAGE_CAP:
                        break
                self._price_capped += 1
            else:
                cap = self.p["max_price"]
            for page, cursor in enumerate(first["cursors"][1:PAGE_CAP], 1):
                self._search(tile, dates, cap, page, cursor)
        if self._price_capped:
            self._warn(
                f"{self._price_capped} crowded map areas had more listings than Airbnb will show. "
                "There, only the cheaper ones were collected in full."
            )

    def _measure(self):
        self._step("Measuring drive times")
        rows = list(self.listings.values())
        calls = iter(range(1, 10_000))
        minutes = self.geo.drive_minutes(
            self.origin, [(r["lat"], r["lng"]) for r in rows],
            on_batch=lambda: self._step("Measuring drive times", next(calls)),
        )
        for r in rows:
            m = minutes.get(snap((r["lat"], r["lng"])))
            r["drive_min"] = None if m is None else round(m * self.buffer)
            if not self._in_reach(m):
                del self.listings[r["id"]]

    def _qualifies(self, r):
        return (r["rating"] or 0) >= self.p["min_rating"] and r["reviews"] >= self.p["min_reviews"]

    def _other_dates(self, stays):
        """Re-price the most promising towns on the remaining dates."""
        towns: dict[str, list] = {}
        for r in self.listings.values():
            if self._qualifies(r):
                towns.setdefault(r["town"], []).append(r)
        best = sorted(towns.values(), key=len, reverse=True)[:FLEX_TOWNS]
        total = len(best) * len(stays)
        for i, dates in enumerate(stays):
            for j, rows in enumerate(best):
                self._step(f"Checking prices for {short_date(dates[0])}", i * len(best) + j, total)
                # Trim stray coordinates so one mislabelled listing can't stretch the box.
                lats, lngs = (
                    quantiles([r[k] for r in rows], n=20) if len(rows) > 1 else [rows[0][k]] * 2
                    for k in ("lat", "lng")
                )
                box = (lats[0] - 0.03, lngs[0] - 0.03, lats[-1] + 0.03, lngs[-1] + 0.03)
                nightly = sorted(r["total"] / self.p["nights"] for r in rows)
                cap = round(nightly[len(nightly) // 2] * 1.2)
                if self.p["max_price"]:
                    cap = min(cap, self.p["max_price"])
                first = self._search(box, dates, cap)
                for page, cursor in enumerate(first["cursors"][1:FLEX_PAGES], 1):
                    self._search(box, dates, cap, page, cursor)

    def _use_best_date(self):
        for r in self.listings.values():
            r.update(min(r["prices"].values(), key=lambda q: q["total"]))

    def _check_reviews(self):
        """Read recent reviews for the best-value candidates, the ones at the top of the list."""
        rows = [r for r in self.listings.values() if self._qualifies(r)]
        picks = by_value(rows)[: self.p["review_checks"]]
        for i, r in enumerate(picks):
            self._step("Reading recent reviews", i, len(picks))
            try:
                r["review_check"] = scan_reviews(self.airbnb.recent_reviews(r["id"]))
            except AirbnbError:
                self._warn("Some reviews could not be read. Those listings are marked unchecked.")

    # -- run -------------------------------------------------------------------------------

    def run(self):
        stopped = False
        try:
            self._step("Finding the start point")
            place = self.geo.locate(self.p["origin"])
            self.origin = (place["lat"], place["lng"])
            self.place = place
            self.buffer = 1 + self.p["traffic_pct"] / 100
            stays = self.p["stays"]
            try:
                self._sweep(stays[0])
                self._measure()
                if len(stays) > 1:
                    self._other_dates(stays[1:])
                    self._measure()
                self._use_best_date()
                self._check_reviews()
            except Cancelled:
                stopped = True
                self._warn("You stopped this scan early, so the results are partial.")
            except Blocked as e:
                self._warn(f"{e} The results are partial. Wait an hour or so before scanning again.")
            except AirbnbError as e:
                if not self.listings:
                    raise
                self._warn(f"{e} The results are partial.")
            if any("drive_min" not in r for r in self.listings.values()):
                self.cancel.clear()
                self._measure()
            self._use_best_date()
            self._finish(stopped)
        except (GeoError, AirbnbError, Blocked) as e:
            self.status.update(state="error", step=str(e))
        except Exception as e:
            self.status.update(state="error", step=f"Unexpected error: {type(e).__name__}: {e}")
            raise

    def _finish(self, stopped):
        rows = []
        for r in self.listings.values():
            r.pop("other_dates", None)
            rows.append({**r, "reliability": reliability(r)})
        self.result = {
            "params": self.p,
            "origin": self.place,
            "listings": rows,
            "warnings": self.warnings,
            "requests": self.airbnb.requests,
            "seconds": round(time.time() - self.started),
            "finished_at": time.time(),
        }
        self.status.update(state="stopped" if stopped else "done", step="Done", found=len(rows))
