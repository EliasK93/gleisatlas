"""The planned timetable of the planner: the free long-distance and regional feeds of gtfs.de
(CC BY 4.0, DELFI e.V.), read into `plan_fahrten.parquet` (the trips with their line, category,
dates and the trip that continues them as the same train), `plan_halte.parquet` (their stops as
our EVAs with planned minutes) and `gruppen.parquet` (the station group of every EVA)."""

import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

import polars as pl

from core.categories import FERN, category_expr, is_excluded_expr
from core.periods import local_time
from core.replay import DayType, day_type, match_legs, sample_days
from core.stopmap import map_stops, station_groups
from pipeline.live import pull, push, storage_token, write_atomic

FEEDS = {
    "fv": "https://download.gtfs.de/germany/fv_free/latest.zip",
    "rv": "https://download.gtfs.de/germany/rv_free/latest.zip",
}
USER_AGENT = "Gleisatlas/0.1 (https://github.com/EliasK93)"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
FAHRTEN = "plan_fahrten.parquet"
HALTE = "plan_halte.parquet"
GRUPPEN = "gruppen.parquet"
REPLAY = "replay.parquet"
# The quality check: a refresh below one of these shares (percent) fails the update. Each is
# 5 points under the lowest value measured on the real data (84.5 % mapped; matched on the
# sample days for 2026-11-15 to 21: 94.7 % on a workday, 93.6 % on a Saturday, 91.9 % on a
# Sunday; docs/planner.md §3). The matched one is per day type, a nationwide holiday counting
# as a Sunday.
MAPPED_MIN = 79.5
MATCHED_MIN = 89.7  # on a workday
MATCHED_MIN_WEEKEND: dict[DayType, float] = {"samstag": 88.6, "sonntag": 86.9}

STR = pl.String
TABLES: dict[str, dict[str, pl.DataType | type[pl.DataType]]] = {
    "routes.txt": {
        "route_id": STR,
        "route_short_name": STR,
        "route_long_name": STR,
        "route_type": pl.Int64,
    },
    "trips.txt": {"route_id": STR, "service_id": STR, "trip_id": STR},
    "stop_times.txt": {
        "trip_id": STR,
        "arrival_time": STR,
        "departure_time": STR,
        "stop_id": STR,
        "stop_sequence": pl.Int64,
    },
    "stops.txt": {
        "stop_id": STR,
        "stop_name": STR,
        "stop_lat": pl.Float64,
        "stop_lon": pl.Float64,
        "parent_station": STR,
    },
    "calendar.txt": {
        **dict.fromkeys(WEEKDAYS, pl.Int8),
        "service_id": STR,
        "start_date": STR,
        "end_date": STR,
    },
    "calendar_dates.txt": {"service_id": STR, "exception_type": pl.Int8, "date": STR},
}
OPTIONAL = ("calendar.txt", "calendar_dates.txt")  # files a feed may lack
OPTIONAL_COLUMNS = ("parent_station", "route_long_name", "route_short_name")


class Plan(NamedTuple):
    trips: pl.DataFrame
    halte: pl.DataFrame
    summary: str
    mapped: float  # the share of the stop times that map to an EVA, in percent
    gruppen: pl.DataFrame  # eva, gruppe: `core.stopmap.station_groups`


class Match(NamedTuple):
    share: float  # percent of `trips` found on at least one of the sample days in the replay table
    trips: int  # the trips running on `day`, the first day of the feed
    day: date
    days: int  # the sample days: the replay table's days before `day` of its day type


def download(directory: Path, urls: Mapping[str, str] = FEEDS) -> dict[str, Path]:
    """Fetch each feed to `directory/<name>.zip` via a temporary sibling, renamed only when the
    file is a zip, so a failed or cut-off download keeps the file already there. Other files in
    the directory stay. Raises OSError (a URL error, a timeout, or a file that is no zip)."""
    directory.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, url in urls.items():
        path, tmp = directory / f"{name}.zip", directory / f"{name}.zip.tmp"
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=120) as resp, tmp.open("wb") as f:
                shutil.copyfileobj(resp, f)
            if not zipfile.is_zipfile(tmp):
                raise OSError(f"{url} did not return a zip file")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        paths[name] = path
    return paths


def _table(z: zipfile.ZipFile, name: str) -> pl.DataFrame:
    """A file of the feed with the columns and types of TABLES. An optional file the feed lacks
    reads as empty, an optional column as null; any other missing column raises."""
    schema = TABLES[name]
    if name in OPTIONAL and name not in z.namelist():
        return pl.DataFrame(schema=schema)
    data = z.read(name)
    present = [c for c in schema if c in pl.read_csv(data, n_rows=0).columns]
    df = pl.read_csv(data, columns=present, schema_overrides={c: schema[c] for c in present})
    absent = [c for c in OPTIONAL_COLUMNS if c in schema and c not in present]
    return df.with_columns(pl.lit(None, schema[c]).alias(c) for c in absent).select(list(schema))


def _text(column: str) -> pl.Expr:
    """The trimmed column, null when empty."""
    trimmed = pl.col(column).str.strip_chars()
    return pl.when(trimmed != "").then(trimmed)


def _minutes(column: str) -> pl.Expr:
    """Minutes since midnight of a "HH:MM:SS" time, which may pass 24:00:00."""
    text = pl.col(column).str.strip_chars()
    hours = text.str.extract(r"^(\d+):", 1).cast(pl.Int32)
    return (hours * 60 + text.str.extract(r"^\d+:(\d+)", 1).cast(pl.Int32)).cast(pl.Int16)


def _service_days(feed: Mapping[str, pl.DataFrame], today: date) -> pl.DataFrame:
    """(service_id, tage): the dates from `today` to the feed's last day on which each service
    runs, by its weekdays between start and end, plus the added and minus the removed dates."""
    calendar, exceptions = feed["calendar.txt"], feed["calendar_dates.txt"]
    calendar = calendar.with_columns(pl.col("start_date", "end_date").str.to_date("%Y%m%d"))
    exceptions = exceptions.with_columns(pl.col("date").str.to_date("%Y%m%d"))
    last: date | None = (
        pl.concat([calendar.select(day="end_date"), exceptions.select(day="date")])
        .select(pl.col("day").max())
        .item()
    )
    empty = pl.DataFrame(schema={"service_id": STR, "tage": pl.List(pl.Date)})
    if last is None or last < today:
        return empty
    horizon = pl.DataFrame({"date": pl.date_range(today, last, interval="1d", eager=True)})
    horizon = horizon.with_columns(weekday=pl.col("date").dt.weekday().cast(pl.Int8))
    weekly = (
        calendar.unpivot(
            on=WEEKDAYS, index=["service_id", "start_date", "end_date"], variable_name="name"
        )
        .filter(pl.col("value") == 1)
        .with_columns(
            weekday=pl.col("name").replace_strict(
                {name: n for n, name in enumerate(WEEKDAYS, start=1)}, return_dtype=pl.Int8
            )
        )
        .join(horizon, on="weekday")
        .filter(pl.col("date").is_between(pl.col("start_date"), pl.col("end_date")))
        .select("service_id", "date")
    )
    changes = exceptions.filter(pl.col("date").is_between(today, last))
    added = changes.filter(pl.col("exception_type") == 1).select("service_id", "date")
    removed = changes.filter(pl.col("exception_type") == 2).select("service_id", "date")
    return (
        pl.concat([weekly, added])
        .unique()
        .join(removed, on=["service_id", "date"], how="anti")
        .sort("service_id", "date")
        .group_by("service_id", maintain_order=True)
        .agg(tage=pl.col("date"))
    )


class Feed(NamedTuple):
    trips: pl.DataFrame  # trip_id, linie, kategorie, tage
    times: pl.DataFrame  # trip_id, stop_id, stop_sequence, an, ab
    stops: pl.DataFrame


def _read_feed(name: str, path: Path, today: date) -> Feed:
    """The rail trips of a feed that run from `today` on, their stop times and the stops. The IDs
    carry the feed's name: stop and trip IDs are only unique within a feed."""
    with zipfile.ZipFile(path) as z:
        feed = {table: _table(z, table) for table in TABLES}
    prefix = f"{name}:"

    def namespaced(*columns: str) -> list[pl.Expr]:
        return [(pl.lit(prefix) + pl.col(c)).alias(c) for c in columns]

    linie = pl.col("linie")
    leading = linie.str.extract(r"^[A-Za-z]+", 0).fill_null("")
    routes = (
        feed["routes.txt"]
        .with_columns(
            linie=pl.coalesce(_text("route_short_name"), _text("route_long_name")).fill_null("")
        )
        .with_columns(
            # the regional feed files EC, TGV and Nightjet under names like "27" or "90N"
            kategorie=pl.when(linie.str.contains(r"^\d+N?$"))
            .then(pl.lit(FERN))
            .otherwise(category_expr(leading)),
            bus=is_excluded_expr(leading),
        )
        .filter((pl.col("route_type") == 2) | pl.col("route_type").is_between(100, 117))
        .filter(~pl.col("bus"))
        .select("route_id", "linie", "kategorie")
    )
    trips = (
        feed["trips.txt"]
        .join(routes, on="route_id")
        .join(_service_days(feed, today), on="service_id")
        .with_columns(namespaced("trip_id"))
        .select("trip_id", "linie", "kategorie", "tage")
    )
    times = (
        feed["stop_times.txt"]
        .with_columns(namespaced("trip_id"))
        .join(trips.select("trip_id"), on="trip_id", how="semi")
        .with_columns(arrival=_minutes("arrival_time"), departure=_minutes("departure_time"))
        .select(
            "trip_id",
            *namespaced("stop_id"),
            "stop_sequence",
            an=pl.coalesce("arrival", "departure"),
            ab=pl.coalesce("departure", "arrival"),
        )
    )
    stops = feed["stops.txt"].with_columns(namespaced("stop_id", "parent_station"))
    return Feed(trips, times, stops)


def _through_links(trips: pl.DataFrame, halte: pl.DataFrame) -> pl.DataFrame:
    """(fahrt, weiter): trip B continues trip A when both are of one feed and line and share a
    date, A's last and B's first stop share a group, B leaves 0 to 3 minutes after A arrives,
    together they visit no group twice but the one they join at (which keeps out turnarounds and
    ring laps), and of the pairs left A has no other B and B no other A. `trips` has trip_id too."""
    stops = halte.group_by("fahrt", maintain_order=True).agg(
        groups=pl.col("gruppe"), an=pl.col("an").last(), ab=pl.col("ab").first()
    )
    ends = trips.select(
        "fahrt", "linie", "tage", feed=pl.col("trip_id").str.extract(r"^([^:]*):")
    ).join(stops, on="fahrt")
    same = ["feed", "linie"]
    # The minute is part of the join key (each A at its arrival and the three minutes after), so
    # the join never builds the pairs of a busy station that are minutes or hours apart.
    arriving = ends.select("fahrt", *same, gruppe=pl.col("groups").list.last(), an="an")
    a = pl.concat(arriving.with_columns(ab=pl.col("an") + k) for k in range(4)).drop("an")
    b = ends.select(*same, weiter="fahrt", gruppe=pl.col("groups").list.first(), ab="ab")
    lists = ends.select("fahrt", "tage", "groups")
    pairs = (
        a.join(b, on=[*same, "gruppe", "ab"])
        .join(lists, on="fahrt")
        .join(lists.rename(lambda c: f"{c}_b"), left_on="weiter", right_on="fahrt_b")
        .filter(pl.col("tage").list.set_intersection("tage_b").list.len() > 0)
        .filter(
            pl.concat_list("groups", "groups_b").list.n_unique()
            == pl.col("groups").list.len() + pl.col("groups_b").list.len() - 1
        )
    )
    return pairs.filter((pl.len().over("fahrt") == 1) & (pl.len().over("weiter") == 1)).select(
        "fahrt", "weiter"
    )


def read_plan(feeds: Mapping[str, Path], stations: pl.DataFrame, today: date) -> Plan:
    """The two plan tables and the group table from the feed files (name to zip) and our stations
    (eva, name, lat, lon), for the dates from `today` on, and the summary line.

    A trip is a rail trip (no bus route) with at least one date and two stops that map to an EVA;
    `fahrt` numbers them densely from 0 in the order of the feed's name and trip ID. Its stops
    are those that map, ordered by planned time (the stop numbers can run out of order), `an` is
    null at the first and `ab` at the last of them. A stop with neither time is left out, a stop
    with one of the two has it as both. `weiter`, the last column of the trip table, is the `fahrt`
    that continues the trip as the same train (`_through_links`), null for most."""
    parts = [_read_feed(name, path, today) for name, path in feeds.items()]
    trips = pl.concat(p.trips for p in parts)
    times = pl.concat(p.times for p in parts)
    stops = pl.concat(p.stops for p in parts)
    # The stops the trips use and their parents, whose names count for the mapping.
    used = stops.join(times.select("stop_id").unique(), on="stop_id", how="semi")
    wanted = pl.concat(
        [used.select("stop_id"), used.select(stop_id="parent_station").drop_nulls()]
    ).unique()
    mapped = map_stops(stops.join(wanted, on="stop_id", how="semi"), stations)
    # linked by their group, the mapped EVAs carry the parent stations into the table
    gruppen = station_groups(stations, mapped.select(link="gruppe", eva="eva"))

    joined = times.join(mapped, on="stop_id")
    stop_times = joined.filter(pl.col("an").is_not_null())
    kept = (
        stop_times.group_by("trip_id")
        .len()
        .filter(pl.col("len") >= 2)
        .select("trip_id")
        .sort("trip_id")
        .with_row_index("fahrt")
        .with_columns(pl.col("fahrt").cast(pl.Int32))
    )
    kept_trips = trips.join(kept, on="trip_id").sort("fahrt")
    first = pl.int_range(pl.len()).over("fahrt") == 0
    last = pl.int_range(pl.len()).over("fahrt") == pl.len().over("fahrt") - 1
    halte = (
        stop_times.join(kept, on="trip_id")
        .sort("fahrt", "an", "stop_sequence")
        .select(
            "fahrt",
            "eva",
            "gruppe",
            an=pl.when(~first).then(pl.col("an")),
            ab=pl.when(~last).then(pl.col("ab")),
        )
        .cast({"an": pl.Int16, "ab": pl.Int16})
    )
    plan_trips = kept_trips.select("fahrt", "linie", "kategorie", "tage").join(
        _through_links(kept_trips, halte), on="fahrt", how="left"
    )
    share = 100 * joined.height / times.height if times.height else 0.0
    tage = plan_trips["tage"].explode().drop_nulls()
    dates = "none" if tage.is_empty() else f"{tage.min()} to {tage.max()}"
    summary = (
        f"gtfs: {share:.1f} % of {times.height} stop times mapped, {plan_trips.height} trips, "
        f"dates {dates}"
    )
    return Plan(plan_trips, halte, summary, share, gruppen)


def build(
    feeds: Mapping[str, Path], stations: pl.DataFrame, today: date
) -> tuple[pl.DataFrame, pl.DataFrame, str]:
    """`read_plan` without the mapped share: the trip table, the stop table and the summary."""
    plan = read_plan(feeds, stations, today)
    return plan.trips, plan.halte, plan.summary


def matched_min(day: date) -> float:
    """The matched share's threshold for the day type of `day`."""
    return MATCHED_MIN_WEEKEND.get(day_type(day), MATCHED_MIN)


def matched_share(plan: Plan, replay: Path) -> Match | None:
    """The share of the plan's trips running on the first day of the feed that the replay table
    holds on at least one of that day's sample days (`core.replay.sample_days`: its days before
    the first day of the same day type), by the leg rule of `core.replay.match_legs` with the
    plan's group table: the trips the planner has history for. A trip's leg is its first mapped
    stop's `ab` to its last mapped stop's `an`. None without trips or without the replay table."""
    trips, gruppen = plan.trips, plan.gruppen
    if trips.is_empty() or not replay.exists():
        return None
    first: date = trips.select(pl.col("tage").list.min().min()).item()
    running = trips.filter(pl.col("tage").list.contains(first)).select("fahrt")
    legs = (  # halte is in time order per trip, and its gruppe is that of the group table
        plan.halte.group_by("fahrt", maintain_order=True)
        .agg(
            ab_eva=pl.col("gruppe").first(),
            ab=pl.col("ab").first(),
            an_eva=pl.col("gruppe").last(),
            an=pl.col("an").last(),
        )
        .join(running, on="fahrt")
        .rename({"fahrt": "key"})
    )
    groups = pl.concat([legs["ab_eva"], legs["an_eva"]]).unique().implode()
    evas = gruppen.filter(pl.col("gruppe").is_in(groups))["eva"].to_list()
    scan = pl.scan_parquet(replay)
    days = sample_days(first, scan.select(pl.col("day").unique()).collect()["day"].to_list())
    # One day at a time: the rows of a workday's 85 days at once peaked at about 4 GB, the job
    # has 1 GiB (docs/planner.md §3).
    found = [
        match_legs(
            legs,
            scan.filter((pl.col("day") == day) & pl.col("eva").is_in(evas))
            .select("eva", "day", "trip", "ab_plan", "an_plan")
            .collect(),
            gruppen,
        )["key"]
        for day in days
    ]
    matched = pl.concat(found).n_unique() if found else 0
    return Match(100 * matched / legs.height, legs.height, first, len(days))


def update_gtfs(
    data_dir: Path, fetch: Callable[[Path], dict[str, Path]], now: datetime
) -> list[str]:
    """Download the feeds with `fetch` (given `data/gtfs`, returns name to zip file), print the
    summary with both shares, and write the plan tables for the Berlin date of `now` on and the
    group table. Returns the `GTFS check FAILED` lines for a share below its threshold, for the
    caller to print and exit on after the rest of the update. A failed check, a failed download
    or a feed that cannot be read prints and leaves the tables of the last run as they are; a
    failed check still writes them when there are none yet."""
    try:
        feeds = fetch(data_dir / "gtfs")
    except Exception as error:  # also a cut-off download, which is not an OSError
        print(f"gtfs: download failed ({error}), the plan tables stay as they were")
        return []
    try:
        stations = pl.read_parquet(
            data_dir / "stations.parquet", columns=["eva", "name", "lat", "lon"]
        )
        plan = read_plan(feeds, stations, local_time(now).date())
        match = matched_share(plan, data_dir / REPLAY)
    except Exception as error:  # a feed that changed shape must not stop the rest of the update
        print(f"gtfs: skipped ({type(error).__name__}: {error}), the plan tables stay as they were")
        return []
    line = plan.summary
    if match:
        line += (
            f", {match.share:.1f} % of {match.trips} trips on {match.day} found in a sample of "
            f"{match.days} days"
        )
    print(line)
    shares = [("mapped", plan.mapped, MAPPED_MIN)]
    if match:
        shares.append(("matched", match.share, matched_min(match.day)))
    failed = [
        f"GTFS check FAILED: {name} share {share:.1f} below {minimum:.1f}"
        for name, share, minimum in shares
        if share < minimum
    ]
    tables = [data_dir / name for name in (FAHRTEN, HALTE, GRUPPEN)]
    if failed and all(table.exists() for table in tables):
        print("gtfs: check failed, the plan tables stay as they were")
        return failed
    write_atomic(plan.trips, tables[0])
    write_atomic(plan.halte, tables[1])
    write_atomic(plan.gruppen, tables[2])
    return failed


def blob_job(
    base: str, work: Path, fetch: Callable[[Path], dict[str, Path]], now: datetime
) -> list[str]:
    """The step as the daily Azure job runs it: `work` starts empty, the stations and the replay
    table come from the blob container at `base` (DATA_URL), `update_gtfs` builds the plan tables
    there, and the three of them go back only when no share is below its threshold. Returns the
    `GTFS check FAILED` lines; exits 1 when nothing was built (a failed download or feed) and
    with one line when an input is missing from the container, since the matched share would
    otherwise go unchecked.
    shortcut: the three files are pushed one after the other, so a request in between sees new
    trips with old stops (the `fahrt` ids are renumbered daily). `push` retries the whole push
    once; when that fails too, the mismatch stays until the next successful run. Write one blob
    with the three tables if it ever bites."""
    token = storage_token()  # first, so a broken identity fails before the download
    inputs = ["stations.parquet", REPLAY]
    pull(base, work, inputs)
    for name in inputs:
        if not (work / name).exists():
            sys.exit(f"{name} is not in the container: run `scripts/azure.py data` first")
    failed = update_gtfs(work, fetch, now)
    tables = [FAHRTEN, HALTE, GRUPPEN]
    if not failed:
        if not all((work / name).exists() for name in tables):
            print("gtfs: no plan tables built, nothing pushed")
            sys.exit(1)
        push(base, work, tables, token)
    return failed


def main(
    argv: list[str],
    fetch: Callable[[Path], dict[str, Path]] = download,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """`python -m pipeline.gtfs`. With DATA_URL set (the Azure job) the tables go through the
    blob container (`blob_job`), else the step runs on `data/` like `pipeline.update` runs it.
    A share below its threshold exits with 1."""
    if argv:
        sys.exit("usage: python -m pipeline.gtfs")
    base = os.environ.get("DATA_URL")
    if base:
        with tempfile.TemporaryDirectory() as work:
            failed = blob_job(base, Path(work), fetch, now())
    else:
        failed = update_gtfs(Path("data"), fetch, now())
    for line in failed:
        print(line)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
