import base64
import socket
import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from withinreach import airbnb as airbnb_module
from withinreach.airbnb import Airbnb, AirbnbError, Blocked, parse_listing
from withinreach.app import ScanRequest, create_app, free_port
from withinreach.cache import Cache
from withinreach.geo import haversine_km, parse_latlng, snap
from withinreach.scan import MAX_DATES, Scan, flexible_dates
from withinreach.score import reliability, scan_reviews

NOIDA = (28.57, 77.33)


def raw_listing(line, rating="4.98 (1,217)", **extra):
    return {
        "__typename": "StaySearchResult",
        "title": "Villa in Agra",
        "avgRatingLocalized": rating,
        "structuredDisplayPrice": {"primaryLine": line},
        "demandStayListing": {
            "id": base64.b64encode(b"DemandStayListing:1049177012641549401").decode(),
            "location": {"coordinate": {"latitude": 27.1, "longitude": 78.0}},
        },
        "paymentMessages": [{"type": "FREE_CANCELLATION_HIGHLIGHT"}],
        **extra,
    }


class FakeGeo:
    """Drive time is straight-line distance at 60 km/h."""

    def locate(self, text):
        return {"name": text, "lat": NOIDA[0], "lng": NOIDA[1]}

    def drive_minutes(self, origin, points, on_batch=None):
        return {snap(p): haversine_km(origin, p) for p in points}


class FakeAirbnb:
    """Serves listings at fixed places, honouring the box, price cap and the 7-page limit."""

    def __init__(self, places, per_page=40, fail_after=None):
        self.places, self.per_page, self.fail_after = places, per_page, fail_after
        self.requests = 0

    def search(self, box, check_in, check_out, *, price_max=0, page=0, **_):
        self.requests += 1
        if self.fail_after and self.requests > self.fail_after:
            raise Blocked("Airbnb is refusing requests (HTTP 429).")
        s, w, n, e = box
        hits = [
            p for p in self.places
            if s <= p["lat"] < n and w <= p["lng"] < e and (not price_max or p["total"] / 2 <= price_max)
        ]
        pages = min(7, -(-len(hits) // self.per_page))
        rows = hits[page * self.per_page : (page + 1) * self.per_page] if page < 7 else []
        return {"listings": [dict(r) for r in rows], "cursors": [str(i) for i in range(pages)]}

    def recent_reviews(self, listing_id):
        return [{"rating": 5, "date": "2026-12-01", "text": "Great"}]


def place(i, lat, lng, total=4000, **extra):
    return {
        "id": str(i), "name": f"Place {i}", "kind": "Home", "town": "Agra", "lat": lat, "lng": lng,
        "total": total, "original_total": None, "rating": 4.9, "reviews": 50, "badges": [],
        "free_cancel": True, "facts": [], "images": [], "other_dates": False, **extra,
    }


def run_scan(fake, **overrides):
    start = date.today() + timedelta(days=30)
    body = {"origin": "Noida", "mode": "exact", "check_in": start, "check_out": start + timedelta(days=2)}
    params, _ = ScanRequest(**{**body, **overrides}).to_params()
    scan = Scan(params, fake, FakeGeo())
    scan.run()
    return scan


# -- parsing -------------------------------------------------------------------------------


def test_parse_uses_discounted_price_and_keeps_id_exact():
    row = parse_listing(raw_listing({"discountedPrice": "₹3,680", "originalPrice": "₹4,600"}))
    assert (row["total"], row["original_total"]) == (3680, 4600)
    assert row["id"] == "1049177012641549401"
    assert (row["rating"], row["reviews"], row["town"], row["kind"]) == (4.98, 1217, "Agra", "Villa")
    assert row["free_cancel"]


def test_parse_handles_unrated_and_unpriced():
    assert parse_listing(raw_listing({"price": "₹900"}, rating="New"))["rating"] is None
    assert parse_listing(raw_listing({})) is None
    assert parse_listing({"__typename": "SomethingElse"}) is None


def test_parse_marks_substituted_dates():
    row = parse_listing(raw_listing({"price": "₹900"}, listingParamOverrides={"checkin": "2027-01-20"}))
    assert row["other_dates"]


# -- scoring -------------------------------------------------------------------------------


def test_many_good_reviews_beat_two_perfect_ones():
    base = {"badges": [], "free_cancel": False}
    proven = reliability({**base, "rating": 4.8, "reviews": 150})["score"]
    unproven = reliability({**base, "rating": 5.0, "reviews": 2})["score"]
    assert proven > unproven


@pytest.mark.parametrize(
    "stars,text,expected",
    [
        (2, "The bathroom was dirty and smelly", ["cleanliness"]),
        (3, "Not as shown in the photos at all", ["misleading"]),
        (1, "Did not feel safe at night", ["safety"]),
        (4, "Lovely place, no bad smell, not dirty", []),
        (5, "I was worried it would be dirty but it was spotless", []),
        (2, "The caretaker never picked up the phone", ["other"]),
        (None, "The host canceled this reservation 2 days before arrival.", ["cancellation"]),
    ],
)
def test_review_flags(stars, text, expected):
    found = scan_reviews([{"rating": stars, "date": "2026-12-01", "text": text}])
    assert [f["type"] for f in found["flags"]] == expected


def test_one_unhappy_guest_counts_once_whatever_they_mention():
    found = scan_reviews([{"rating": 1, "date": "", "text": "dirty, unsafe, scam"}, {"rating": 5, "date": "", "text": "ok"}])
    assert len(found["flags"]) == 3 and found["unhappy"] == 1


def test_complaints_lower_the_score_and_are_capped():
    bad = scan_reviews([{"rating": 1, "date": "", "text": "dirty, unsafe, scam"}] * 10)
    assert bad["penalty"] == 40
    row = {"rating": 4.9, "reviews": 100, "badges": [], "free_cancel": True}
    assert reliability({**row, "review_check": bad})["score"] == reliability(row)["score"] - 40


# -- dates and validation ------------------------------------------------------------------


def test_weekends_start_on_friday_and_fit_the_range():
    stays, found = flexible_dates(date(2027, 1, 1), date(2027, 1, 31), 2, True)
    assert [s[0] for s in stays] == ["2027-01-01", "2027-01-08", "2027-01-15", "2027-01-22", "2027-01-29"]
    assert stays[-1][1] == "2027-01-31" and found == 5


def test_long_ranges_are_sampled_evenly():
    stays, found = flexible_dates(date(2027, 1, 1), date(2027, 3, 31), 3, False)
    assert len(stays) == MAX_DATES and found > MAX_DATES
    assert stays[0][0] == "2027-01-01" and stays[-1][1] == "2027-03-31"


def test_bad_requests_are_rejected():
    soon = date.today() + timedelta(days=5)
    for bad in (
        {"check_in": soon, "check_out": soon},
        {"check_in": date.today() - timedelta(days=1), "check_out": soon},
        {"check_in": soon, "check_out": soon + timedelta(days=1), "min_hours": 3, "max_hours": 2},
        {},
    ):
        with pytest.raises(ValueError):
            ScanRequest(origin="Noida", **bad)


def test_parse_latlng():
    assert parse_latlng("28.57, 77.33") == (28.57, 77.33)
    assert parse_latlng("Noida") is None and parse_latlng("128, 77") is None


# -- scanning ------------------------------------------------------------------------------


def test_drive_limits_are_enforced():
    fake = FakeAirbnb([
        place(1, 28.6, 77.4),  # next door
        place(2, 27.6, 77.7),  # about 115 km
        place(3, 25.0, 77.3),  # far away
    ])
    assert [r["id"] for r in run_scan(fake).result["listings"]] == ["2"]


@pytest.mark.parametrize("meals", [True, False])
def test_meals_option_reaches_every_search(meals):
    class Recording(FakeAirbnb):
        def search(self, *a, breakfast, **kw):
            seen.add(breakfast)
            return super().search(*a, **kw)

    seen = set()
    start = date.today() + timedelta(days=30)
    run_scan(
        Recording([place(1, 27.6, 77.6)]), meals=meals, mode="flexible", weekends=False,
        from_date=start, to_date=start + timedelta(days=4),
    )
    assert seen == {meals}


def test_crowded_areas_are_split_until_everything_is_found():
    places = [place(i, 27.5 + (i % 30) / 100, 77.5 + (i // 30) / 100) for i in range(900)]
    assert len(run_scan(FakeAirbnb(places)).result["listings"]) == 900


def test_one_packed_spot_still_yields_its_cheapest():
    places = [place(i, 27.6, 77.6, total=1000 + i * 10) for i in range(1000)]
    result = run_scan(FakeAirbnb(places)).result
    assert min(r["total"] for r in result["listings"]) == 1000
    assert any("crowded" in w for w in result["warnings"])


def test_block_midway_keeps_partial_results():
    places = [place(i, 27.5 + (i % 30) / 100, 77.5 + (i // 30) / 100) for i in range(900)]
    scan = run_scan(FakeAirbnb(places, fail_after=40))
    assert scan.status["state"] == "done" and scan.result["listings"]
    assert any("partial" in w for w in scan.result["warnings"])


def test_reviews_are_read_for_the_best_value_places_first():
    good = place(1, 27.6, 77.6, 2000, badges=["GUEST_FAVORITE"])
    pricey = place(2, 27.6, 77.61, 9000)
    result = run_scan(FakeAirbnb([pricey, good]), review_checks=1).result
    assert [r["id"] for r in result["listings"] if "review_check" in r] == ["1"]


def test_flexible_picks_each_listings_cheapest_date():
    class Varying(FakeAirbnb):
        def search(self, box, check_in, check_out, **kw):
            out = super().search(box, check_in, check_out, **kw)
            for r in out["listings"]:
                r["total"] = 2000 if check_in == self.cheap else 3000
            return out

    start = date.today() + timedelta(days=30)
    fake = Varying([place(1, 27.6, 77.6, 3000), place(2, 27.61, 77.61, 3000)])
    fake.cheap = (start + timedelta(days=2)).isoformat()
    scan = run_scan(fake, mode="flexible", from_date=start, to_date=start + timedelta(days=6), nights=2, weekends=False)
    assert {(r["total"], r["check_in"]) for r in scan.result["listings"]} == {(2000, fake.cheap)}


# -- client --------------------------------------------------------------------------------


def make_client(monkeypatch):
    monkeypatch.setattr(airbnb_module.time, "sleep", lambda s: None)
    monkeypatch.setattr(airbnb_module.api, "get", lambda proxy: "key")
    return Airbnb(Cache(":memory:"), pause=(0, 0))


def test_client_gives_up_politely_when_refused(monkeypatch):
    client = make_client(monkeypatch)

    def refuse(*a):
        raise Exception("Not corret status code: ", 429, " response body: ", "")

    monkeypatch.setattr(airbnb_module.search, "get", refuse)
    with pytest.raises(Blocked):
        client.search((27, 77, 28, 78), "2027-01-15", "2027-01-17")
    assert client.requests == 3


def test_client_refreshes_stale_query_id_once_and_caches(monkeypatch):
    client = make_client(monkeypatch)

    def respond(*a):
        if a[-1] != "fresh":
            raise Exception("Not corret status code: ", 400, " response body: ", "")
        rows = [raw_listing({"price": "₹900"})]
        return {"data": {"presentation": {"staysSearch": {"results": {"searchResults": rows}}}}}

    monkeypatch.setattr(airbnb_module.search, "get", respond)
    monkeypatch.setattr(airbnb_module.search, "fetch_stays_search_hash", lambda: "fresh")
    for _ in range(2):
        assert len(client.search((27, 77, 28, 78), "2027-01-15", "2027-01-17")["listings"]) == 1
    assert client.requests == 2


def test_meals_option_asks_airbnb_for_breakfast_and_is_saved_separately(monkeypatch):
    client, asked = make_client(monkeypatch), []

    def respond(*a):
        asked.append(a[13])
        return {"data": {"presentation": {"staysSearch": {"results": {"searchResults": []}}}}}

    monkeypatch.setattr(airbnb_module.search, "get", respond)
    for breakfast in (False, True, True):
        client.search((27, 77, 28, 78), "2027-01-15", "2027-01-17", breakfast=breakfast)
    assert asked == [[], [16]]


def test_client_reports_a_changed_format(monkeypatch):
    client = make_client(monkeypatch)
    monkeypatch.setattr(airbnb_module.search, "get", lambda *a: {"errors": ["nope"]})
    monkeypatch.setattr(airbnb_module.search, "fetch_stays_search_hash", lambda: "fresh")
    with pytest.raises(AirbnbError):
        client.search((27, 77, 28, 78), "2027-01-15", "2027-01-17")


# -- server --------------------------------------------------------------------------------


def test_scan_through_the_api():
    cache = Cache(":memory:")
    app = create_app(cache, lambda: FakeAirbnb([place(1, 27.6, 77.6)]), FakeGeo())
    api = TestClient(app)
    start = date.today() + timedelta(days=30)
    body = {"origin": "Noida", "check_in": str(start), "check_out": str(start + timedelta(days=2))}
    assert api.get("/api/scan").json() == {"state": "idle"}
    assert api.post("/api/scan", json=body).status_code == 200
    for _ in range(100):
        if api.get("/api/scan").json()["state"] != "running" and api.get("/api/result").json():
            break
        time.sleep(0.02)
    rows = api.get("/api/result").json()["listings"]
    assert [r["id"] for r in rows] == ["1"] and rows[0]["review_check"]["checked"] == 1
    assert api.post("/api/reviews/999").status_code == 404
    assert api.get("/api/scan", headers={"host": "evil.example"}).status_code == 400


def test_busy_ports_are_skipped():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert free_port(port) > port
