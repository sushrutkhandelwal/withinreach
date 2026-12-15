# Stayfinder

Finds cheap, reliable Airbnbs across every town within a drive-time limit, and ranks them in one place. For example: the best-value places within 3 hours of Noida, for any weekend next month.

It is a small web page that runs on your own computer. There is no account, API key or server to set up.

## Install

You need [Git](https://git-scm.com/downloads), an internet connection and **uv**, which installs Python and everything else for you.

**1. Install uv**

```sh
# macOS or Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then open a new terminal, and check that `uv --version` prints a version number.

**2. Download the code**

```sh
git clone git@github.com:sushrutkhandelwal/stayfinder.git
cd stayfinder
```

The repository is private, so your GitHub account needs access to it. If you don't use SSH keys with GitHub, use the [GitHub CLI](https://cli.github.com) instead: run `gh auth login`, then `gh repo clone sushrutkhandelwal/stayfinder`.

**3. Start it**

```sh
uv run stayfinder
```

The first start takes a little longer while it downloads Python 3.12 or newer (if you don't have it) and the packages. Your browser then opens http://127.0.0.1:8790. If that port is busy it uses the next free one and prints the address.

Press `Ctrl+C` in the terminal to stop. To start again later, run the same command from the `stayfinder` folder.

Developed and tested on macOS. Nothing in it is Mac-only, but Linux and Windows have not been tested.

## Your first search

1. Enter where you are starting from, such as `Noida`. Coordinates like `28.57,77.32` work too.
2. Set the shortest and longest drive, in hours. The shortest is 1 hour by default, so your own city doesn't swamp the results. Set it to 0 to include nearby places.
3. Pick **Exact dates**, or **Flexible** to compare stays of a set length across a date range.
4. Press **Search the area**. A first search over a large area takes about 8 minutes. You can stop at any time and keep what it has found.
5. Click a town to see only its places. Click a reliability score to see how it was worked out, with quotes from unhappy guests.

For a quick trial, set the longest drive to 1.5 hours and **Most Airbnb requests** to 20, under **Reliability and scan settings**. That takes about 2 minutes and covers only part of the area.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| Drive, in hours | 1 to 3 | Shortest and longest drive to include, up to 12 |
| Place | Entire place | Entire place, private room or any |
| Most per night | No limit | Skips anything dearer, in ₹ |
| Lowest rating, fewest reviews | 4.7 and 20 | What counts as a good place. Also filters results already on screen |
| Reviews to read for | Top 25 listings | How many listings get their recent reviews checked |
| Traffic allowance | 15% | Added to drive times, which have no live traffic |
| Most Airbnb requests | 250 | Limits the search of the area. Search again to continue where it left off. Reading reviews and checking other dates come on top |
| Free cancellation only | Off | Leaves out places without it |

Command-line options:

```sh
uv run stayfinder --port 9000     # start from a different port
uv run stayfinder --no-browser    # don't open the browser
```

Prices are in Indian rupees. The currency is not a setting yet.

## How a scan works

1. Looks up your start point and works out which map areas you can reach in time (OpenStreetMap and OSRM).
2. Searches each area on Airbnb. Airbnb shows at most 280 places per area, so crowded areas are split into smaller ones. If a small area is still too crowded, only its cheaper places are collected in full.
3. Measures the drive to every place found and drops those outside your limits.
4. For flexible dates, re-prices the ten towns with the most well-reviewed places on up to seven more dates.
5. Reads up to 50 recent reviews for the strongest candidates and looks for complaints.

### Reliability score (0 to 100)

| Part | Points |
| --- | --- |
| Rating, pulled towards 4.6 when there are few reviews | 55 |
| Number of reviews, full marks at 100 | 15 |
| Guest favourite or Superhost | 15 |
| Free cancellation on your dates | 15 |
| Complaints in recent reviews (cleanliness, safety, cancellations, misleading listing) | up to -40 |

A complaint counts only in a review of 4 stars or fewer, except host cancellations, which always count. It is keyword matching in English, so read the quotes before ruling a place out.

**Best value**, the default order, is half reliability and half price.

## Limits

- Airbnb has no public API and its terms don't allow scraping. Keep this personal and low volume. It sends one request every 1 to 2 seconds, and stops if Airbnb keeps refusing.
- Prices are before taxes. Airbnb blurs locations by up to about a kilometre.
- Flexible dates search the whole area only for the first date, so other dates can miss some places.

## Your data

Everything stays in `data/cache.db` on your computer, which Git ignores. Searches are kept for 12 hours and reviews for 7 days, so repeating a scan only fetches what is missing. To start fresh, stop the app and delete the file.

The page can only be opened from your own computer. The app contacts Airbnb, OpenStreetMap (place search and map), OSRM (drive times) and Google Fonts.

## If something goes wrong

| Problem | What to do |
| --- | --- |
| `uv: command not found` | Open a new terminal after installing uv |
| `Permission denied (publickey)` or `Repository not found` when cloning | Your GitHub login has no access. Use the GitHub CLI steps above, signed in to an account that has it |
| "No place found" | Add the state or country, or enter coordinates |
| "Airbnb is refusing requests" | Wait an hour or so. What it found so far is kept |
| "Airbnb's search format has changed" | Airbnb changed its site. Look up the newest version of [pyairbnb](https://pypi.org/project/pyairbnb/) and install it with `uv add pyairbnb==<version>`. If there isn't a newer one, the code needs a fix |
| "The drive-time service is not responding" | The free routing server is busy. Try again in a few minutes |

## Development

```sh
uv run pytest
```

The tests use fake data and don't contact Airbnb.

| File | What it does |
| --- | --- |
| `stayfinder/app.py` | Web server and settings |
| `stayfinder/scan.py` | The scan, step by step |
| `stayfinder/airbnb.py` | Requests to Airbnb, with waits and retries |
| `stayfinder/geo.py` | Place lookup and drive times |
| `stayfinder/score.py` | Reliability score and complaint detection |
| `stayfinder/cache.py` | Saved results |
| `stayfinder/static/` | The page. Plain HTML, CSS and JavaScript with no build step |
