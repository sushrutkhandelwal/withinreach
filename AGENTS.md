# Notes for coding agents

Within Reach finds cheap, reliable Airbnbs across every town within a drive-time limit. It is a local web app: Python 3.12, FastAPI and uvicorn, a SQLite cache, and a page in plain HTML, CSS and JavaScript with no build step. [README.md](README.md) explains what it does for users. This file is for agents such as Claude Code, Codex and Cursor working in this repository.

## Commands

```sh
uv sync                              # install Python and the packages into .venv
uv run pytest                        # tests: fake data, no network, a few seconds
uv run withinreach --no-browser      # serve on http://127.0.0.1:8790 (next free port if busy)
uv run withinreach --port 9000 --no-browser
```

The server prints its address on its first line. Run it in the background, and stop it when you are done.

## Run a search without the browser

The page talks to a small JSON API, which you can call directly.

```sh
# Start a scan. Dates must be in the future. Only one scan runs at a time.
curl -s -X POST http://127.0.0.1:8790/api/scan -H 'Content-Type: application/json' -d '{
  "origin": "Noida", "min_hours": 1, "max_hours": 1.5,
  "check_in": "2027-01-08", "check_out": "2027-01-10",
  "max_requests": 20, "review_checks": 10
}'

curl -s http://127.0.0.1:8790/api/scan          # progress: poll every few seconds
curl -s -X POST http://127.0.0.1:8790/api/scan/stop   # stop early and keep what was found
curl -s http://127.0.0.1:8790/api/result        # the latest finished scan
```

- `POST /api/scan` takes the fields of `ScanRequest` in `withinreach/app.py`, which has every default and limit. For flexible dates send `"mode": "flexible"` with `from_date`, `to_date`, `nights` and `weekends` in place of `check_in` and `check_out`. Errors come back as HTTP 422 with a plain-English message.
- `GET /api/scan` returns `state` (`idle`, `running`, `done`, `stopped` or `error`), `step`, `done`, `total` and `found`. When the state is `error`, `step` holds the message.
- `GET /api/result` returns `params`, `origin`, `warnings`, `requests`, `seconds` and `listings`. Each listing has `id`, `name`, `town`, `kind`, `total` (whole stay, before taxes, in rupees), `rating`, `reviews`, `drive_min`, `free_cancel`, `badges`, `images`, `reliability` (`score` and its `parts`), and `review_check` when its reviews were read. Its page is `https://www.airbnb.com/rooms/<id>`.
- `POST /api/reviews/<id>` reads one listing's recent reviews and updates its score.
- The result holds every place found. The page shows only "good" ones, with `rating >= min_rating` and `reviews >= min_reviews`, and ranks them by `withinreach.score.by_value`.

To list the ten best-value good places from the latest result:

```sh
uv run python - <<'EOF'
import json, urllib.request
from withinreach.score import by_value
r = json.load(urllib.request.urlopen("http://127.0.0.1:8790/api/result"))
p = r["params"]
good = [x for x in r["listings"] if (x["rating"] or 0) >= p["min_rating"] and x["reviews"] >= p["min_reviews"]]
for x in by_value(good)[:10]:
    print(f'Rs {x["total"] / p["nights"]:,.0f}/night  score {x["reliability"]["score"]}  {x["drive_min"]} min  '
          f'{x["town"]}: {x["name"]}  https://www.airbnb.com/rooms/{x["id"]}')
EOF
```

## Keep the user's data safe

`data/cache.db` holds the user's saved searches and the result their page shows. A scan through `uv run withinreach` replaces that result. When you are testing rather than searching for the user, run a separate server with its own data file:

```sh
uv run python -c "import uvicorn; from withinreach.app import create_app; from withinreach.cache import Cache; \
uvicorn.run(create_app(Cache('/tmp/withinreach-test.db')), host='127.0.0.1', port=8791)"
```

Never commit, delete or edit `data/cache.db` without asking. Git already ignores `data/`.

## Rules for live requests

Airbnb has no public API and its terms don't allow automated access, so keep live traffic small and polite.

- Don't touch Airbnb from tests. Tests use the fakes in `tests/test_withinreach.py` and must pass offline.
- When you need a live check, run one small scan: `max_requests` of 10 to 20, a longest drive of about 1.5 hours, and `review_checks` of 10 or fewer. Run one scan at a time and never in a loop.
- Don't shorten the pause between requests (`Airbnb.pause` and `Geo.pause`). Don't add proxies, rotating identities, captcha solving or anything else that gets around a refusal.
- If a scan reports "Airbnb is refusing requests", stop and tell the user. Don't retry.
- OpenStreetMap's place search and the OSRM demo server are free shared services. Keep the generic `User-Agent` in `withinreach/geo.py`, and never put the user's name or email in any request.

## Code map

| File | What it does |
| --- | --- |
| `withinreach/app.py` | FastAPI app, `ScanRequest` with every setting and its limits, the JSON API, `main()` |
| `withinreach/scan.py` | `Scan.run()`: find the start point, search reachable map areas, measure drives, price other dates, read reviews |
| `withinreach/airbnb.py` | Paced, cached requests to Airbnb, retries and backing off, and parsing a search result into a listing |
| `withinreach/geo.py` | Place lookup (OpenStreetMap Nominatim) and drive times (OSRM) |
| `withinreach/score.py` | Reliability score, complaint keywords, best-value ranking |
| `withinreach/cache.py` | SQLite key-value store with a maximum age on reads |
| `withinreach/static/` | The page: `index.html`, `app.js`, `style.css`, design tokens in `tokens.css`, Leaflet in `vendor/` |
| `tests/test_withinreach.py` | All tests, with a fake Airbnb and a fake drive-time service |

## Making changes

- **The server must stay on this computer only.** Keep the `127.0.0.1` bind and the `TrustedHostMiddleware` in `app.py`, which stops other websites reaching the API.
- **The page stays plain.** Plain HTML, CSS and JavaScript with no framework, bundler or npm. Colours and fonts come from the variables in `tokens.css`.
- **Write messages for people.** Errors and warnings shown on the page are plain English and say what to do next, as in `ScanRequest._check` and `Scan.run`.
- **Adding a setting** touches six places: a field on `ScanRequest` in `app.py`, its use in `scan.py` or `airbnb.py`, an input in `index.html`, `payload()` in `app.js`, the settings table in `README.md`, and a test. If it changes what Airbnb is asked, add it to the cache key in `Airbnb.search` only when it is set, so searches saved earlier stay valid.
- **pyairbnb is pinned** in `pyproject.toml` because it tracks Airbnb's private request format. Upgrade it only when searches break: `uv add pyairbnb==<version>`, then run the tests and one small live scan.
- **The scoring is explainable.** Every reliability point is shown on the page. If you change the score in `score.py`, update the table in `README.md` and `PARTS` in `app.js`.

## Checking your work

1. `uv run pytest` passes.
2. For a page change, start a test server on its own data file (above), load it and look at it, including at phone width.
3. For a change to scanning or parsing, run one small live scan as described in [Rules for live requests](#rules-for-live-requests), and confirm that places, drive times and scores look sensible.
