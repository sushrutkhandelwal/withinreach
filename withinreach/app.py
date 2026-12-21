"""Local web server. Binds to this computer only."""

import argparse
import socket
import threading
import webbrowser
from datetime import date
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .airbnb import Airbnb, AirbnbError, Blocked
from .cache import Cache
from .geo import Geo
from .scan import Scan, flexible_dates, short_date
from .score import reliability, scan_reviews

STATIC = Path(__file__).parent / "static"


class ScanRequest(BaseModel):
    origin: str = Field(min_length=2, max_length=200)
    min_hours: float = Field(1, ge=0, le=12)
    max_hours: float = Field(3, gt=0, le=12)
    traffic_pct: int = Field(15, ge=0, le=100)
    adults: int = Field(2, ge=1, le=16)
    children: int = Field(0, ge=0, le=15)
    max_price: int = Field(0, ge=0)  # per night, 0 = no limit
    place_type: Literal["", "Entire home/apt", "Private room"] = "Entire home/apt"
    free_cancel_only: bool = False
    meals: bool = False  # only places where the host says breakfast is provided
    min_rating: float = Field(4.7, ge=0, le=5)
    min_reviews: int = Field(20, ge=0)
    review_checks: int = Field(25, ge=0, le=60)
    max_requests: int = Field(250, ge=10, le=600)
    mode: Literal["exact", "flexible"] = "exact"
    check_in: date | None = None
    check_out: date | None = None
    from_date: date | None = None
    to_date: date | None = None
    nights: int = Field(2, ge=1, le=28)
    weekends: bool = True

    @model_validator(mode="after")
    def _check(self):
        if self.min_hours >= self.max_hours:
            raise ValueError("The minimum drive must be shorter than the maximum.")
        start, end = (
            (self.check_in, self.check_out) if self.mode == "exact" else (self.from_date, self.to_date)
        )
        if not start or not end:
            raise ValueError("Pick both dates.")
        if start < date.today():
            raise ValueError("The first date is in the past.")
        if end <= start:
            raise ValueError("The second date must be after the first.")
        if self.mode == "exact" and (end - start).days > 28:
            raise ValueError("Stays longer than 28 nights are not supported.")
        return self

    def to_params(self) -> tuple[dict, list[str]]:
        params = self.model_dump(mode="json")
        if self.mode == "exact":
            params["nights"] = (self.check_out - self.check_in).days
            params["stays"] = [(params["check_in"], params["check_out"])]
            return params, []
        stays, fits = flexible_dates(self.from_date, self.to_date, self.nights, self.weekends)
        if not stays:
            raise HTTPException(422, "No stay of that length fits between those dates.")
        params["stays"] = stays
        notes = []
        if fits > len(stays):
            notes.append(f"{fits} possible stays fit your range. These {len(stays)} were checked, spread evenly.")
        if len(stays) > 1:
            notes.append(
                f"The whole area was searched for {short_date(stays[0][0])}. Other dates were checked in the "
                "ten towns with the most well-reviewed places, so they can miss some listings."
            )
        return params, notes


def create_app(cache: Cache | None = None, airbnb_factory=None, geo: Geo | None = None) -> FastAPI:
    app = FastAPI(title="Within Reach")
    # Refuse other hostnames, so a website you visit can't reach this server through DNS tricks.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    cache = cache or Cache()
    geo = geo or Geo(cache)
    airbnb_factory = airbnb_factory or (lambda: Airbnb(cache))
    lock = threading.Lock()
    current: dict = {"scan": None}

    def run(scan: Scan):
        try:
            scan.run()
        finally:
            if scan.result:
                cache.put("last_result", scan.result)

    @app.post("/api/scan")
    def start(req: ScanRequest):
        params, notes = req.to_params()
        with lock:
            scan = current["scan"]
            if scan and scan.status["state"] == "running":
                raise HTTPException(409, "A scan is already running. Stop it first.")
            scan = current["scan"] = Scan(params, airbnb_factory(), geo)
            scan.warnings.extend(notes)
        threading.Thread(target=run, args=(scan,), daemon=True).start()
        return scan.status

    @app.get("/api/scan")
    def status():
        scan = current["scan"]
        return scan.status if scan else {"state": "idle"}

    @app.post("/api/scan/stop")
    def stop():
        if current["scan"]:
            current["scan"].cancel.set()
        return {"ok": True}

    @app.get("/api/result")
    def result():
        return cache.get("last_result") or {}

    @app.post("/api/reviews/{listing_id}")
    def check_reviews(listing_id: str):
        saved = cache.get("last_result") or {"listings": []}
        row = next((r for r in saved["listings"] if r["id"] == listing_id), None)
        if row is None:
            raise HTTPException(404, "That listing is not in the latest results.")
        if current["scan"] and current["scan"].status["state"] == "running":
            raise HTTPException(409, "Wait for the scan to finish first.")
        try:
            row["review_check"] = scan_reviews(airbnb_factory().recent_reviews(listing_id))
        except (AirbnbError, Blocked) as e:
            raise HTTPException(502, str(e)) from e
        row["reliability"] = reliability(row)
        cache.put("last_result", saved)
        return row

    app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
    return app


def free_port(first: int) -> int:
    """First port nobody answers on. Binding alone isn't proof: macOS lets two servers overlap."""
    for port in range(first, first + 20):
        with socket.socket() as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise SystemExit(f"No free port between {first} and {first + 19}. Try --port.")


def main():
    parser = argparse.ArgumentParser(description="Find cheap, reliable Airbnbs within a drive.")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    port = free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"Within Reach is running at {url} (press Ctrl+C to stop)", flush=True)
    if not args.no_browser:
        threading.Timer(1, webbrowser.open, [url]).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
