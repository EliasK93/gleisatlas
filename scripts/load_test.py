"""Planner searches at once against a running API, for the scaling thresholds in docs/server.md §5.

    uv run python scripts/load_test.py https://gleisatlas.de/api
    uv run python scripts/load_test.py http://localhost:8317 --datum 2026-12-22

Ten relations (the six of the DB comparison in docs/planner.md §5 and four long ones), 2, 5 and
10 searches at once, each relation in turn; prints the median and the slowest time per level.
"""

import argparse
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from urllib.parse import urlencode

RELATIONS = (
    ("08000207", "08000080"),  # Köln Hbf, Dortmund Hbf
    ("08011160", "08010304"),  # Berlin Hbf, Rostock Hbf
    ("08000105", "08000244"),  # Frankfurt (Main) Hbf, Mannheim Hbf
    ("08002549", "08000050"),  # Hamburg Hbf, Bremen Hbf
    ("08000001", "08000046"),  # Aachen Hbf, Siegen Hbf
    ("08003200", "08010101"),  # Kassel-Wilhelmshöhe, Erfurt Hbf
    ("08000199", "08000261"),  # Kiel Hbf, München Hbf
    ("08000096", "08000284"),  # Stuttgart Hbf, Nürnberg Hbf
    ("08000152", "08010205"),  # Hannover Hbf, Leipzig Hbf
    ("08010085", "08011160"),  # Dresden Hbf, Berlin Hbf
)
LEVELS = (2, 5, 10)


def summary(seconds: list[float]) -> tuple[float, float]:
    """Median and maximum."""
    return statistics.median(seconds), max(seconds)


def search(base: str, von: str, nach: str, datum: date) -> tuple[float, int]:
    """Seconds and HTTP status of one search for 08:00 (0 when the server cannot be reached)."""
    query = urlencode({"von": von, "nach": nach, "datum": datum.isoformat(), "zeit": "08:00"})
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(f"{base}/verbindungen?{query}", timeout=120) as r:
            r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except OSError:
        code = 0
    return time.perf_counter() - start, code


def level(base: str, n: int, datum: date) -> list[tuple[float, int]]:
    jobs = [RELATIONS[i % len(RELATIONS)] for i in range(n)]
    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(lambda r: search(base, r[0], r[1], datum), jobs))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Time planner searches at once.")
    parser.add_argument("base", help="the API's base URL, e.g. https://gleisatlas.de/api")
    parser.add_argument(
        "--datum",
        type=date.fromisoformat,
        default=date.today() + timedelta(days=1),
        help="the travel date, inside the plan tables (default: tomorrow)",
    )
    args = parser.parse_args(argv)
    base = args.base.rstrip("/")
    # the first search after a start loads the planner's tables: timed, not counted
    took, code = search(base, *RELATIONS[0], args.datum)
    print(f"warm-up: {took:.1f} s, HTTP {code}")
    failed = int(code != 200)
    for n in LEVELS:
        results = level(base, n, args.datum)
        bad = [code for _, code in results if code != 200]
        median, slowest = summary([s for s, _ in results])
        note = f", {len(bad)} failed (HTTP {sorted(set(bad))})" if bad else ""
        print(f"{n:>2} at once: median {median:.1f} s, max {slowest:.1f} s{note}")
        failed += len(bad)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
