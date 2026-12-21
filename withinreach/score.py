"""Reliability scoring. Every point is explainable, and the UI shows the breakdown."""

import math
import re

PRIOR_RATING, PRIOR_WEIGHT = 4.6, 15  # a new listing is assumed average until reviews say otherwise
TRUST_POINTS = {"TOP_X_GUEST_FAVORITE": 15, "GUEST_FAVORITE": 13, "SUPERHOST": 12}
MAX_PENALTY = 40

_FLAGS = {
    "cleanliness": r"dirty|filthy|unclean|unhygienic|not (?:very |so |at all |that |properly )?(?:clean|hygienic)"
    r"|stain(?:s|ed)\b|stink\w*|smell(?:s|y|ed|ing)?\b|foul|cockroach\w*|bed ?bugs?|\brats?\b|\bmice\b"
    r"|mou?ld\w*|insects?",
    "safety": r"unsafe|not (?:very |so |at all )?safe|(?:did ?n.?t|never) fe(?:el|lt) (?:very )?safe|stolen|theft"
    r"|harass\w*|hidden camera|no locks?\b|lock (?:was|is) broken|threaten\w*",
    "cancellation": r"host cancel+ed|cancel+ed (?:by the host|on us|last minute|our|my)|last.minute cancel\w*"
    r"|denied (?:us )?(?:check.?in|entry)|refused (?:us )?(?:check.?in|entry)|overbook\w*|double.?book\w*",
    "misleading": r"mis-?lead\w*|not (?:as|like) (?:shown|described|advertised|pictured|(?:in )?(?:the )?(?:photos?|pictures?|pics))"
    r"|nothing like|(?:photos?|pictures?|pics) (?:are|were) (?:old|fake|deceiving|deceptive|different|edited)"
    r"|different from (?:the )?(?:photos?|pictures?|pics|listing)|\bfake\b|\bscam\w*|\bfraud\w*|\bcheat\w*",
}
FLAGS = {name: re.compile(p, re.I) for name, p in _FLAGS.items()}
AUTO_CANCEL = re.compile(r"host cancel+ed (?:this|my|our|the) reservation", re.I)
NEGATED = re.compile(r"\b(?:no|not|never|without|zero|nothing|isn.?t|wasn.?t)\s+(?:\w+\s+){0,2}$", re.I)


def _quote(text: str, m: re.Match) -> str:
    start, end = max(0, m.start() - 80), min(len(text), m.end() + 80)
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def scan_reviews(reviews: list[dict]) -> dict:
    """Find complaints in recent reviews.

    Keywords alone misfire ("no bad smell"), so a match counts only when the guest also gave
    4 stars or fewer. Host cancellations count whatever the stars, and so does any review of
    3 stars or fewer, even when no keyword explains it.
    """
    flags, weight, unhappy = [], 0.0, 0
    for r in reviews:
        text = re.sub(r"<[^>]+>|\s+", " ", r["text"]).strip()
        stars = r["rating"]
        is_low = stars is not None and stars <= 3
        hit_weight = 1.0 if is_low else 0.0
        before = len(flags)
        if AUTO_CANCEL.search(text) or (stars is not None and stars <= 4):
            for name, pattern in FLAGS.items():
                m = next(
                    (m for m in pattern.finditer(text) if not NEGATED.search(text[: m.start()])), None
                )
                if m:
                    flags.append(
                        {"type": name, "stars": stars, "date": r["date"], "quote": _quote(text, m)}
                    )
                    hit_weight = max(hit_weight, 2.0 if name == "safety" else 1.0)
        if is_low and len(flags) == before:  # unhappy for a reason the keywords don't cover
            quote = text[:200] + ("…" if len(text) > 200 else "")
            flags.append({"type": "other", "stars": stars, "date": r["date"], "quote": quote})
        weight += hit_weight
        unhappy += len(flags) > before
    n = len(reviews)
    return {
        "checked": n,
        "unhappy": unhappy,
        "flags": flags,
        "penalty": round(min(MAX_PENALTY, 150 * weight / n)) if n else 0,
    }


def reliability(listing: dict) -> dict:
    """0-100: rating 55, review volume 15, trusted host 15, free cancellation 15, minus complaints."""
    n = listing["reviews"]
    adjusted = (PRIOR_RATING * PRIOR_WEIGHT + (listing["rating"] or 0) * n) / (PRIOR_WEIGHT + n)
    parts = {
        "rating": round(55 * min(1, max(0, (adjusted - 4.3) / 0.65))),
        "volume": round(15 * min(1, math.log1p(n) / math.log1p(100))),
        "host": max((TRUST_POINTS.get(b, 0) for b in listing["badges"]), default=0),
        "cancellation": 15 if listing["free_cancel"] else 0,
        "complaints": -(listing.get("review_check") or {}).get("penalty", 0),
    }
    return {"score": max(0, sum(parts.values())), "parts": parts, "adjusted_rating": round(adjusted, 2)}


def by_value(rows: list[dict]) -> list[dict]:
    """Best value first: half reliability, half price rank. app.js ranks the same way."""
    cheap = sorted(rows, key=lambda r: r["total"])
    last = max(1, len(rows) - 1)
    value = {r["id"]: reliability(r)["score"] / 2 + 50 * (1 - i / last) for i, r in enumerate(cheap)}
    return sorted(rows, key=lambda r: -value[r["id"]])
