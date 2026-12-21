"""Polite client for Airbnb's public (logged-out) search and reviews.

There is no official API. pyairbnb supplies the request format; pacing, caching, retries and
parsing live here. If Airbnb pushes back we slow down and then stop. We don't try to evade it.
"""

import hashlib
import json
import random
import re
import time

from curl_cffi import requests
from pyairbnb import api, reviews, search
from pyairbnb.standardize import decode_listing_id, encode_room_id

from .cache import Cache

PAGE_CAP = 7  # Airbnb never lists more than 7 pages (280 listings) for one map area
SEARCH_TTL = 12 * 3600
REVIEWS_TTL = 7 * 86400
BREAKFAST = 16  # Airbnb's amenity number for "Breakfast is provided", the only meal hosts can tick


class Blocked(RuntimeError):
    """Airbnb is refusing requests."""


class AirbnbError(RuntimeError):
    """Airbnb answered, but not in a form we understand. It has probably changed its site."""


def _money(text) -> int | None:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    return round(float(m[0].replace(",", ""))) if m else None


def _rating(text) -> tuple[float | None, int]:
    """'4.98 (217)' -> (4.98, 217). Unrated listings say 'New'."""
    m = re.match(r"\s*(\d(?:[.,]\d+)?)\s*\(([\d,]+)\)", text or "")
    return (float(m[1].replace(",", ".")), int(m[2].replace(",", ""))) if m else (None, 0)


def parse_listing(r: dict) -> dict | None:
    if r.get("__typename") != "StaySearchResult":
        return None
    stay = r.get("demandStayListing") or {}
    coord = (stay.get("location") or {}).get("coordinate") or {}
    line = (r.get("structuredDisplayPrice") or {}).get("primaryLine") or {}
    total = _money(line.get("discountedPrice") or line.get("price") or line.get("originalPrice"))
    listing_id = decode_listing_id(stay.get("id") or "")
    if not listing_id or not total or coord.get("latitude") is None or coord.get("longitude") is None:
        return None
    title = r.get("title") or ""
    kind, _, town = title.partition(" in ")
    rating, n_reviews = _rating(r.get("avgRatingLocalized"))
    facts = (r.get("structuredContent") or {}).get("primaryLine") or []
    name = ((stay.get("description") or {}).get("name") or {}).get(
        "localizedStringWithTranslationPreference"
    )
    override = r.get("listingParamOverrides") or {}
    return {
        "id": str(listing_id),  # ids exceed JavaScript's safe integer range
        "name": name or title,
        "kind": kind,
        "town": town or "Unknown",
        "lat": coord["latitude"],
        "lng": coord["longitude"],
        "total": total,
        "original_total": _money(line.get("originalPrice")),
        "rating": rating,
        "reviews": n_reviews,
        "badges": [
            (b.get("loggingContext") or {}).get("badgeType") for b in r.get("badges") or []
        ],
        "free_cancel": any(
            m.get("type") == "FREE_CANCELLATION_HIGHLIGHT" for m in r.get("paymentMessages") or []
        ),
        "facts": [f["body"] for f in facts if f.get("body")],
        "images": [
            p["picture"]
            for p in (r.get("contextualPictures") or [])[:5]
            if str(p.get("picture", "")).startswith("https://")
        ],
        # Set when Airbnb substitutes other dates for the ones asked for.
        "other_dates": bool(override.get("checkin") or override.get("checkout")),
    }


class Airbnb:
    def __init__(self, cache: Cache, pause=(1.0, 2.0), currency="INR"):
        self.cache = cache
        self.pause = pause
        self.currency = currency
        self.requests = 0
        self._key = None
        self._hash = ""
        self._last = 0.0

    def _wait(self):
        delay = random.uniform(*self.pause) - (time.time() - self._last)
        if delay > 0:
            time.sleep(delay)
        self._last = time.time()

    def _call(self, fn):
        """Run one Airbnb request: pace it, back off when refused, refresh the query id once."""
        refreshed = False
        refusals = failures = 0
        while True:
            self._wait()
            self.requests += 1
            try:
                if self._key is None:
                    self._key = api.get("")
                return fn()
            except requests.exceptions.RequestException as e:
                status = getattr(getattr(e, "response", None), "status_code", None) or 0
                detail = type(e).__name__
            except AirbnbError as e:
                status, detail = 400, str(e)
            except Exception as e:  # pyairbnb raises bare Exception(message, status, ...)
                status = next((a for a in e.args if isinstance(a, int)), 0)
                detail = str(e)[:200]
            if status in (403, 429, 503):
                refusals += 1
                if refusals > 2:
                    raise Blocked(f"Airbnb is refusing requests (HTTP {status}).")
                time.sleep(30 * refusals)
            elif status in (400, 404) and not refreshed:
                refreshed = True
                try:
                    self._hash = search.fetch_stays_search_hash()
                except Exception as e:
                    raise AirbnbError(f"Airbnb's search format has changed ({detail}).") from e
            else:
                failures += 1
                if status in (400, 404) or failures > 2:
                    raise AirbnbError(f"Airbnb request failed ({detail}).")
                time.sleep(3 * failures)

    def search(self, box, check_in, check_out, *, adults=2, children=0, price_max=0,
               place_type="", free_cancel=False, breakfast=False, page=0, cursor="") -> dict:
        """One page of results for box=(south, west, north, east). price_max is per night."""
        south, west, north, east = (round(v, 5) for v in box)
        query = [south, west, north, east, check_in, check_out, adults, children, price_max,
                 place_type, free_cancel, self.currency, page]
        if breakfast:  # added only when set, so searches saved before this option still count
            query.append("breakfast")
        key = "search:" + hashlib.sha1(json.dumps(query).encode()).hexdigest()
        hit = self.cache.get(key, SEARCH_TTL)
        if hit:
            return hit

        def fetch():
            raw = search.get(
                self._key, cursor, check_in, check_out, north, east, south, west, 11,
                self.currency, place_type, 0, price_max, [BREAKFAST] if breakfast else [], free_cancel, adults, children,
                0, 0, 0, 0, "en", "", self._hash,
            )
            try:
                return raw["data"]["presentation"]["staysSearch"]["results"]
            except (KeyError, TypeError):
                raise AirbnbError(str(raw.get("errors") or "unexpected response")[:200]) from None

        results = self._call(fetch)
        rows = [parse_listing(r) for r in results.get("searchResults") or []]
        out = {
            "listings": [r for r in rows if r and not r["other_dates"]],
            "cursors": (results.get("paginationInfo") or {}).get("pageCursors") or [],
        }
        self.cache.put(key, out)
        return out

    def recent_reviews(self, listing_id: str) -> list[dict]:
        """Up to 50 most recent reviews."""
        key = f"reviews:{listing_id}"
        hit = self.cache.get(key, REVIEWS_TTL)
        if hit is not None:
            return hit
        rows = self._call(
            lambda: reviews.get_from_offset(
                self._key, 0, encode_room_id(listing_id), self.currency, "en", ""
            )
        )
        out = [
            {
                "rating": r.get("rating"),
                "date": (r.get("createdAt") or "")[:10],
                "text": ((r.get("localizedReview") or {}).get("comments") or r.get("comments") or ""),
            }
            for r in rows
        ]
        self.cache.put(key, out)
        return out
