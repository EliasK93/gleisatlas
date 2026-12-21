"""The one pipeline command: process every remote month not yet done, then the complete raw days
after the last month and the current day so far, then combine."""

import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import polars as pl
from huggingface_hub import list_repo_files

from core.delay import PLAUSIBLE_MAX, PLAUSIBLE_MIN
from core.lines import (
    is_train_number,
    line_ids,
    line_name_expr,
    line_table,
    networks,
    no_live_data,
    top_ends,
)
from core.periods import full_coverage_start, large_stations, local_midnight_utc, local_time
from core.sections import line_axis, orient_axis, trip_key_expr
from pipeline.aggregate import (
    aggregate,
    check_schema,
    clean,
    coverage_report,
    day_gaps,
    day_hours,
    days,
    dropped,
    ends,
    line_hours,
    line_trips,
    lines,
    meta,
    month_networks,
    routes,
    runs,
    sections,
    stations,
    stop_counts,
    with_coords,
)
from pipeline.coords import OUT as COORDS
from pipeline.coords import main as fetch_coords
from pipeline.gtfs import download as download_gtfs
from pipeline.gtfs import update_gtfs
from pipeline.live import large_evas, write_atomic
from pipeline.raw import (
    REPO,
    RawSource,
    day_runs,
    day_tables,
    download,
    fchg_pass,
    raw_gaps,
    remote_source,
    stop_rows,
)

MONTH_FILES = (
    "aggregate",
    "lines",
    "ends",
    "networks",
    "stations",
    "meta",
    "days",
    "day_gaps",
    "day_hours",
    "sections",
    "routes",
    "runs",
    "line_hours",
    "line_trips",
    "stops",
)
AGGREGATE_ORDER = ("month", "eva", "weekday", "hour", "gruppe", "bucket")
DAYS_ORDER = ("day", "eva", "gruppe", "bucket")
DAY_HOURS_ORDER = ("day", "hour", "eva", "gruppe", "bucket")
# About one day's rows (24.5 M rows over 822 days), so a one-day filter skips the other row groups.
# shortcut: no test reads the row groups (neither Polars nor an installed library exposes them);
# the evidence is the /tageskarte memory measurement in docs/day-history.md §5; if pyarrow becomes
# a dependency, a test of the row-group metadata is short
DAYS_ROW_GROUP = 50_000


# `day_gaps` is rewritten for every raw day on each update
DAY_FILES = ("days", "hours", "day_hours", "runs")
# `fahrten.parquet` (the trips of the Bildfahrplan) holds this many days, ending on the last day of
# `tage.parquet`, and `replay.parquet` (the same stops for the planner's replay) REPLAY_DAYS.
WINDOW_DAYS = 28
REPLAY_DAYS = 120
# Sort orders of the two trip files: by line for the Bildfahrplan, by station for the replay.
FAHRTEN_ORDER = ("linie", "day", "trip", "num")
REPLAY_ORDER = ("eva", "day", "trip", "num")
# Rows per row group of the trip files: about the stops of one busy line on one day, so reading a
# line and a day (`fahrten.parquet` is sorted by both) touches one or two groups of the thousand
# or so; for `replay.parquet` it is the stops of a few stations.
FAHRTEN_ROW_GROUP = 10_000
# Files whose first `fchg` request lies this close after the previous file's last one are one run
# (separate runs are at least about 5 minutes apart).
SAME_RUN = timedelta(seconds=60)
# A run with fewer `fchg` requests than this share of the largest run died partway: the stations it
# never asked would count their late stops as on time. Failed requests are rare, so 90 % is safe.
FULL_RUN = 0.9
# The large steps work in key ranges of about this many input rows (`key_ranges`), and the trip
# files in chunks of this many days, so the update stays under 1.5 GB on two threads
# (docs/pipeline.md §5). A range never splits one key, so the largest key is the floor.
# shortcut: the tables `process` concatenates from its parts and sorts whole (the largest, a
# month's `aggregate` of 4.3 M rows, peaks at about 1.0 GB) and the eager tables of `combine` grow
# with the stations and months; write them in ranges too if a step nears the limit again.
PART_ROWS = 1_000_000
CHUNK_DAYS = 2


def key_ranges(lf: pl.LazyFrame, key: pl.Expr, nulls_last: bool = False) -> list[pl.Expr]:
    """Filters that split `lf` by `key` into ranges of about PART_ROWS rows, in the order `sort`
    puts the keys (nulls first, or last with `nulls_last`). At least one, so an empty `lf` gives
    one empty range."""
    counts = lf.group_by(k=key).agg(pl.len().cast(pl.Int64)).sort("k").collect(engine="streaming")
    bounds = (
        counts.drop_nulls("k")
        .group_by((pl.col("len").cum_sum() - pl.col("len")) // PART_ROWS, maintain_order=True)
        .agg(lo=pl.col("k").first(), hi=pl.col("k").last())
    )
    ranges = [key.is_between(pl.lit(lo), pl.lit(hi)) for lo, hi in bounds.select("lo", "hi").rows()]
    if counts["k"].has_nulls():
        ranges.insert(len(ranges) if nulls_last else 0, key.is_null())
    return ranges or [pl.lit(True)]


def _sink(lf: pl.LazyFrame, path: Path, row_group_size: int | None = None) -> None:
    """Stream `lf` into a temporary sibling, then rename, like `write_atomic`."""
    tmp = path.with_name(f"{path.name}.tmp")
    lf.sink_parquet(tmp, row_group_size=row_group_size)
    os.replace(tmp, path)


def write_parts(
    path: Path, frames: Iterable[pl.LazyFrame], row_group_size: int | None = None
) -> None:
    """Write `frames` one after the other into `path`: each is computed alone and written to a
    folder beside `path`, then they are streamed into `path` in their order (`_sink`). So only one
    frame is in memory at a time; frames of consecutive key ranges, each sorted, give a sorted
    file."""
    folder = path.with_name(f"{path.name}.parts")
    shutil.rmtree(folder, ignore_errors=True)  # a crash
    folder.mkdir()
    parts: list[Path] = []
    for frame in frames:
        parts.append(folder / f"{len(parts)}.parquet")
        frame.sink_parquet(parts[-1])
    _sink(pl.scan_parquet(parts), path, row_group_size)
    shutil.rmtree(folder)


def _complete(month_dir: Path) -> bool:
    # shortcut: looks only at the folder, so a month HuggingFace replaces later is not fetched again
    # and a change to the per-month logic needs data/months/ deleted by hand; record a version per
    # folder if either happens often.
    return all((month_dir / f"{name}.parquet").exists() for name in MONTH_FILES)


def _day_done(day_dir: Path) -> bool:
    return all((day_dir / f"{name}.parquet").exists() for name in DAY_FILES)


def process(src: Path, month: str, out: Path) -> str:
    """Write the month's tables to `out` via a temporary sibling, renamed only when all are
    written, so a crash never leaves a half-complete month. Returns the cleaning summary.
    The source is cleaned in station ranges into parts (a part cleans like the whole, see `Parts`),
    the cleaned rows are split again by trip, and each table is built part by part and written
    before the next one."""
    lf = pl.scan_parquet(src)
    check_schema(lf)
    tmp = out.with_name(f"{out.name}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    work = tmp / "parts"
    work.mkdir(parents=True)

    def split(rows: Callable[[pl.Expr], pl.LazyFrame], ranges: list[pl.Expr], name: str):
        paths = [work / f"{name}-{i}.parquet" for i in range(len(ranges))]
        for path, part in zip(paths, ranges, strict=True):
            rows(part).sink_parquet(path)
        return [pl.scan_parquet(p) for p in paths]

    station_ranges = key_ranges(lf, pl.col("eva"))
    dups, bad = map(sum, zip(*(dropped(lf.filter(r)) for r in station_ranges), strict=True))
    by_station = split(lambda r: clean(lf.filter(r)), station_ranges, "station")
    cleaned = pl.concat(by_station)
    # By a prefix of the trip key: its ranges never split a trip, sort like the key, and count in
    # a tenth of the memory (about 100,000 values a month instead of 1.2 M trips).
    by_trip = split(cleaned.filter, key_ranges(cleaned, trip_key_expr().str.head(9)), "trip")
    nets = month_networks(by_station)
    tables: dict[str, Callable[[], pl.DataFrame]] = {
        "aggregate": lambda: aggregate(by_station),
        "lines": lambda: lines(by_station),
        "ends": lambda: ends(by_station),
        "networks": lambda: nets,
        "stations": lambda: stations(by_station),
        "meta": lambda: meta(by_station, month),
        "days": lambda: days(by_station),
        "day_gaps": lambda: day_gaps(by_station, month),
        "sections": lambda: sections(by_trip),
        "routes": lambda: routes(by_trip),
        "line_trips": lambda: line_trips(by_trip, nets),
        "stops": lambda: stop_counts(by_station),
    }
    for name, table in tables.items():
        table().write_parquet(tmp / f"{name}.parquet")
    write_parts(tmp / "runs.parquet", (runs(p).lazy() for p in by_trip))
    # Two tables too large to concatenate from the station parts and sort (and a line's hours
    # would sit in many parts): written in ranges of their first key instead.
    planned = pl.col("arrival_planned_time").dt.date()
    write_parts(
        tmp / "day_hours.parquet",
        (
            day_hours(cleaned.filter(r)).lazy()
            for r in key_ranges(cleaned, planned, nulls_last=True)
        ),
    )
    write_parts(
        tmp / "line_hours.parquet",
        (
            line_hours(cleaned.filter(r), nets).lazy()
            for r in key_ranges(cleaned, line_name_expr(), nulls_last=True)
        ),
    )
    shutil.rmtree(work)
    shutil.rmtree(out, ignore_errors=True)  # an incomplete earlier attempt
    tmp.rename(out)
    return f"dropped {dups} duplicates and {bad} implausible rows"


def process_day(day: date, files: list[Path], boundary: datetime, out: Path) -> str:
    """Write a raw day's tables to `out` via a temporary sibling, like `process`; returns a note."""
    rows = stop_rows(files)
    day_days, hours, hour_days = day_tables(rows, day, boundary)
    tmp = out.with_name(f"{out.name}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    day_days.write_parquet(tmp / "days.parquet")
    hours.write_parquet(tmp / "hours.parquet")
    hour_days.write_parquet(tmp / "day_hours.parquet")
    day_runs(rows, day, boundary).write_parquet(tmp / "runs.parquet")
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return f"{rows.height} stops, {day_days['n'].sum()} counted"


def _raw_dirs(data_dir: Path) -> list[Path]:
    """The raw day folders `combine` adds: processed, with their gaps, and not superseded by a
    complete monthly folder (the monthly file wins)."""
    months = {d.name for d in (data_dir / "months").glob("????-??") if _complete(d)}
    return sorted(
        d
        for d in (data_dir / "days").glob("????-??-??")
        if _day_done(d) and (d / "day_gaps.parquet").exists() and d.name[:7] not in months
    )


def _write_gaps(days_dir: Path) -> None:
    """Judge the missing hours of every raw day against the raw days of its month so far, so the
    usual level grows with the month and earlier days are re-judged."""
    by_month: dict[str, list[Path]] = {}
    for d in sorted(days_dir.glob("????-??-??")):
        if _day_done(d):
            by_month.setdefault(d.name[:7], []).append(d)
    for dirs in by_month.values():
        day_list = [date.fromisoformat(d.name) for d in dirs]
        gaps = raw_gaps(pl.concat(pl.read_parquet(d / "hours.parquet") for d in dirs), day_list)
        for d, day in zip(dirs, day_list, strict=True):
            gaps.filter(pl.col("day") == day).write_parquet(d / "day_gaps.parquet")


def update_days(data_dir: Path, raw: RawSource) -> None:
    """Process the complete raw days after the last complete monthly folder into `data/days/`. A day
    is complete once a complete `fchg` run from after the next local midnight exists (see
    `day_complete`). It reads the raw files of the UTC folders before it, of its own and after it:
    the runs write the early plan hours of a day (00:00 to 03:00) into the folder before, and the
    late changes into the next. Days already done are skipped.
    shortcut: a day's raw files are downloaded again if its folder is lost or the parse logic
    changes; keeping them would cost about 250 MB per day.
    shortcut: an empty folder after the day (the source lost a whole UTC day) stalls every later
    day until it appears or the monthly file arrives; skipping it needs a rule for the day after."""
    days_dir = data_dir / "days"
    months = sorted(d.name for d in (data_dir / "months").glob("????-??") if _complete(d))
    last = datetime.strptime(months[-1], "%Y-%m") if months else None
    day = date(last.year + last.month // 12, last.month % 12 + 1, 1) if last else None
    stale = [d for d in days_dir.glob("????-??-??*") if d.name[:7] in months]
    if stale and day:
        # The boundary moved: the new first day was processed under the old one. First, so a
        # crash leaves it to be redone.
        shutil.rmtree(days_dir / day.isoformat(), ignore_errors=True)
    for d in days_dir.glob("????-??-??*"):
        if d.name.endswith(".tmp") or d.name[:7] in months:  # a crash, or the monthly file wins
            shutil.rmtree(d, ignore_errors=True)
    if not day:
        return
    boundary, step = datetime.combine(day, time()), timedelta(days=1)
    with tempfile.TemporaryDirectory() as tmp:
        downloaded: dict[str, Path] = {}  # each folder is needed by three days in a row

        def get(key: str) -> Path:
            if key not in downloaded:
                downloaded[key] = raw.fetch(key, Path(tmp))
            return downloaded[key]

        while True:  # until the first day that is not complete yet
            out = days_dir / day.isoformat()
            if not _day_done(out):
                before, own, following = (raw.files(day + n * step) for n in (-1, 0, 1))
                if not day_complete(raw, own + following, day):
                    break
                if not own:
                    print(f"{day}: no raw files in its own folder (the source lost the day)")
                files = [get(k) for k in before + own + following]
                summary = process_day(day, files, boundary, out)
                print(f"{day}: processed from raw, {summary}")
                for key in before:  # the next day starts at its own folder
                    if key in downloaded:
                        downloaded.pop(key).unlink()
            day += step
    _write_gaps(days_dir)


def newest_fchg(raw: RawSource, keys: list[str]) -> tuple[str, datetime] | None:
    """The newest of `keys` (in time order) with a `fchg` snapshot, and that snapshot's time
    (naive UTC). The newest file may hold none (a run whose requests failed): look back."""
    spans = ((k, raw.fchg_span(k)) for k in reversed(keys))
    return next(((k, s[1]) for k, s in spans if s is not None), None)


def day_complete(raw: RawSource, keys: list[str], day: date) -> bool:
    """Whether a complete `fchg` run started after the local midnight that ends `day`: by then the
    late changes of its stops are in (a run before it gives a day that is too good, by 1 to 2
    %-points). `keys` are the files of the UTC folders of `day` and the day after, in time order.
    Files within SAME_RUN of each other are one run, as a run can be split over two files at UTC
    midnight; the last run, when it ends within SAME_RUN before a UTC midnight, may still be
    missing its other half and does not count until a later file exists. A run that died partway
    has fewer requests than FULL_RUN of the largest run of the files and does not count either.
    shortcut: assumes a run splits only at a UTC midnight (one case seen); a split elsewhere needs
    the answered stations compared. Reads two columns of every file of two folders per pending day
    (about 12 small remote reads); cache the spans if updates run often."""
    spans = sorted(s for k in keys if (s := raw.fchg_span(k)))
    runs: list[tuple[datetime, datetime, int]] = []  # start, end, number of requests
    for first, last, count in spans:
        if runs and first - runs[-1][1] <= SAME_RUN:
            start, _, total = runs.pop()
            runs.append((start, last, total + count))
        else:
            runs.append((first, last, count))
    if (
        runs
        and datetime.combine(runs[-1][1].date() + timedelta(1), time()) - runs[-1][1] <= SAME_RUN
    ):
        runs.pop()
    midnight = local_midnight_utc(day + timedelta(days=1))
    biggest = max((count for *_, count in runs), default=0)
    return any(start >= midnight and count >= FULL_RUN * biggest for start, _, count in runs)


def update_rest(data_dir: Path, raw: RawSource, now: datetime, large: list[str]) -> None:
    """Write `heute_rest.parquet`: the local day of `now` so far, from the raw files of the UTC
    folders before it and of its own. `day_hours` of the stops planned on the day at the large
    stations (`large`) that answered in the newest `fchg` pass, only the hours before the local
    hour the pass started, plus that start as `stand` (UTC); like the live collector's run start,
    the stops of the hour the pass started in are not settled. No pass of the day yet gives no
    rows, so an earlier file never stays.
    shortcut: every update downloads both UTC folders again (about 2 x 160 MB); keep them in a
    local cache if updates run often."""
    day = local_time(now).date()
    keys = raw.files(day - timedelta(days=1)) + raw.files(day)
    newest = newest_fchg(raw, keys)
    stand, cut, answered = None, 0, set[str]()
    with tempfile.TemporaryDirectory() as tmp:
        files: dict[str, Path] = {}
        if newest and local_time(newest[1].replace(tzinfo=UTC)).date() == day:
            files[newest[0]] = raw.fetch(newest[0], Path(tmp))
            start, answered = fchg_pass(files[newest[0]])
            stand = start.replace(tzinfo=UTC) if start else None
            seen = local_time(stand) if stand else None
            cut = seen.hour if seen and seen.date() == day else 0
        paths = [files.get(k) or raw.fetch(k, Path(tmp)) for k in keys] if cut else []
        rows = stop_rows(paths)
    today = rows.sort("time", "id").lazy().filter(pl.col("arrival_planned_time").dt.date() == day)
    keep = pl.col("eva").is_in(sorted(answered & set(large)))
    rest = day_hours(today).filter(pl.col("hour") < cut, keep)
    write_atomic(
        rest.with_columns(stand=pl.lit(stand, pl.Datetime("us", "UTC"))),
        data_dir / "heute_rest.parquet",
    )
    print(f"{day} so far: {rest['n'].sum()} stops before {cut:02d}:00 from raw, stand {stand}")


def _scan(dirs: list[Path], name: str) -> pl.LazyFrame:
    """One table over all months, with `month` from the folder name where the table has none."""
    frames = [pl.scan_parquet(d / f"{name}.parquet") for d in dirs]
    return pl.concat(
        lf if "month" in lf.collect_schema() else lf.with_columns(month=pl.lit(d.name))
        for d, lf in zip(dirs, frames, strict=True)
    )


def _read(dirs: list[Path], name: str) -> pl.DataFrame:
    return _scan(dirs, name).collect()


def write_large(data_dir: Path) -> list[str]:
    """Write `large.parquet` (one column `eva`, sorted) from the `days.parquet` and
    `monate.parquet` just written: the large stations by the one core rule, so the collector job
    and the API need not read the big `days.parquet`. Empty without a month before full coverage.
    Returns the EVAs."""
    monate = pl.read_parquet(data_dir / "monate.parquet")
    start = full_coverage_start(dict(zip(monate["month"], monate["stations"], strict=True)))
    days = pl.scan_parquet(data_dir / "days.parquet")
    evas = large_stations(days, start).collect()["eva"].to_list() if start else []
    write_atomic(pl.DataFrame({"eva": evas}, schema={"eva": pl.String}), data_dir / "large.parquet")
    return evas


def combine(data_dir: Path, replay: bool = False) -> None:
    """Write the files the API reads from all complete month folders; the day tables (`days`,
    `day_hours`, `tage`) also take the raw days after the last month. `replay` also writes the
    planner's `replay.parquet`.
    shortcut: rewrites every file on every run, also when nothing is new; skip unchanged inputs if
    the run time starts to matter."""
    dirs = sorted(d for d in (data_dir / "months").glob("????-??") if _complete(d))
    raw_dirs = _raw_dirs(data_dir)
    # A month file can hold stops of the next month (a trip across midnight), so the whole is
    # sorted, in ranges of the month (a month's table is sorted whole, as in `process`).
    aggregates = pl.scan_parquet([d / "aggregate.parquet" for d in dirs])
    write_parts(
        data_dir / "aggregate.parquet",
        (
            aggregates.filter(r).sort(*AGGREGATE_ORDER, nulls_last=True)
            for r in key_ranges(aggregates, pl.col("month"), nulls_last=True)
        ),
    )

    def per_day(name: str, order: tuple[str, ...], *columns: str, large: list[str] | None = None):
        # An edge day can sit in two month files, or in the last month and the first raw day: sum
        # it per key. In day ranges, so one range's rows are in memory at a time.
        rows = pl.scan_parquet([d / f"{name}.parquet" for d in [*dirs, *raw_dirs]])
        if large is not None:
            rows = rows.filter(pl.col("eva").is_in(large))
        write_parts(
            data_dir / f"{name}.parquet",
            (
                rows.filter(r)
                .group_by(order)
                .agg(pl.col("n").sum())
                .select(*columns, "n")
                .sort(order, nulls_last=True)
                for r in key_ranges(rows, pl.col("day"), nulls_last=True)
            ),
            DAYS_ROW_GROUP,
        )

    per_day("days", DAYS_ORDER, "day", "gruppe", "eva", "bucket")
    # The hour table covers only the large stations (the day map's today needs no others); month
    # and day folders keep theirs whole. They are found in the two files just written.
    write_atomic(_read(dirs, "meta").sort("month"), data_dir / "monate.parquet")
    write_atomic(
        _read(dirs, "stops")
        .group_by("eva", "gruppe", "month")
        .agg(pl.col("n").sum())
        .sort("eva", "month", "gruppe"),
        data_dir / "halte.parquet",
    )
    large = write_large(data_dir)
    per_day("day_hours", DAY_HOURS_ORDER, "day", "hour", "gruppe", "eva", "bucket", large=large)
    write_atomic(
        pl.concat(pl.read_parquet(d / "day_gaps.parquet") for d in [*dirs, *raw_dirs]).sort("day"),
        data_dir / "tage.parquet",
    )

    per_month = _read(dirs, "stations")
    names = (
        per_month.sort("month")  # group_by keeps the row order inside a group
        .group_by("eva")
        .agg(name=pl.col("name").drop_nulls().last(), n=pl.col("n").sum())
    )
    st = with_coords(names.sort("eva"), pl.read_parquet(data_dir / "coords.parquet"))
    write_atomic(st, data_dir / "stations.parquet")
    print(coverage_report(st))

    month_nets = _read(dirs, "networks")
    nets = networks(
        month_nets.select("name", group=pl.concat_str("month", pl.lit("|"), "net"), eva="eva")
    )
    by_name = _scan(dirs, "lines")
    stops = by_name.group_by("name", "eva", "train_type").agg(pl.col("n").sum()).collect()
    all_ends = _read(dirs, "ends").group_by("name", "eva", "dest").agg(pl.col("n").sum())
    keys = ["linie", "eva", "gruppe", "month", "bucket"]
    line_of = line_ids(nets).select("name", "eva", "linie")
    cells = by_name.join(line_of.lazy(), on=["name", "eva"])
    write_parts(
        data_dir / "lines.parquet",
        (
            cells.filter(r).group_by(keys).agg(pl.col("n").sum()).sort(keys, nulls_last=True)
            for r in key_ranges(cells, pl.col("linie"), nulls_last=True)
        ),
    )
    n, bucket = pl.col("n"), pl.col("bucket")
    counts = (
        pl.scan_parquet(data_dir / "lines.parquet")
        .group_by("linie")
        .agg(
            n=n.sum(),
            zero=n.filter(bucket == 0).sum(),
            cancelled=n.filter(bucket.is_null()).sum(),
        )
        .collect()
    )
    flags = counts.select(
        "linie", ohne_echtzeit=no_live_data(pl.col("n"), pl.col("zero"), pl.col("cancelled"))
    )
    write_atomic(
        line_table(nets, stops, all_ends)
        .join(flags, on="linie", how="left")
        .with_columns(zug=is_train_number(pl.col("name")))
        .select("linie", "name", "label", "typ", "zug", "ohne_echtzeit"),
        data_dir / "linien.parquet",
    )
    write_line_sections(data_dir, dirs, line_of, top_ends(all_ends, line_of))
    write_line_profiles(data_dir, dirs, line_of)
    write_trips(data_dir, [*dirs, *raw_dirs], line_of)
    if replay:
        write_trips(data_dir, [*dirs, *raw_dirs], line_of, "replay", REPLAY_DAYS, REPLAY_ORDER)


def write_line_profiles(data_dir: Path, dirs: list[Path], line_of: pl.DataFrame) -> None:
    """Write `linien_stunden.parquet` (the delay histogram per line, weekday, hour and month) and
    `takt.parquet` (the trips per line, group and month), only for the lines of `linien.parquet`
    and sorted by line and month. A month table holds the month's network `net`, its lowest EVA:
    that is an EVA of the network, so `line_of` (name, eva, linie) maps it to the line."""
    known = pl.scan_parquet(data_dir / "linien.parquet").select("linie")

    def of_line(name: str, keys: list[str], total: str, *columns: str) -> Iterable[pl.LazyFrame]:
        rows = (
            _scan(dirs, name)
            .join(line_of.lazy(), left_on=["name", "net"], right_on=["name", "eva"])
            .join(known, on="linie", how="semi")
        )
        return (  # in line ranges, so one range's rows are in memory at a time
            rows.filter(r)
            .group_by(keys)
            .agg(pl.col(total).sum())
            .sort(keys, nulls_last=True)
            .select(columns)
            for r in key_ranges(rows, pl.col("linie"), nulls_last=True)
        )

    write_parts(
        data_dir / "linien_stunden.parquet",
        of_line(
            "line_hours",
            ["linie", "month", "gruppe", "weekday", "hour", "bucket"],
            "n",
            *("linie", "gruppe", "weekday", "hour", "month", "bucket", "n"),
        ),
    )
    write_parts(
        data_dir / "takt.parquet",
        of_line(
            "line_trips", ["linie", "month", "gruppe"], "trips", "linie", "gruppe", "month", "trips"
        ),
    )


def write_trips(
    data_dir: Path,
    folders: list[Path],
    line_of: pl.DataFrame,
    name: str = "fahrten",
    window_days: int = WINDOW_DAYS,
    order: tuple[str, ...] = FAHRTEN_ORDER,
) -> None:
    """Write `<name>.parquet`: the stops of the trips of the last `window_days` days (ending on
    the last day of `tage.parquet`), for the lines of `linien.parquet`, sorted by `order`.
    `folders` are the month folders, then the raw day folders; only those that reach into the
    window are read, and of a stop in two places the first copy stays. A trip finds its line by
    line name and the station of its first stop, like the sections. `line_of` is (name, eva,
    linie).
    Built in two passes, so only a part is in memory at a time: the days in chunks of CHUNK_DAYS
    (a trip has one `day`, so the dedupe and its line are exact per chunk), each chunk sorted by
    the first key of `order`; then ranges of that key read from the chunks and sorted whole."""
    last = pl.read_parquet(data_dir / "tage.parquet").select(pl.col("day").max()).item()
    first = last - timedelta(days=window_days - 1)
    reached = [f / "runs.parquet" for f in folders if f.name[:7] >= f"{first:%Y-%m}"]
    known = pl.read_parquet(data_dir / "linien.parquet").select("linie")
    path = data_dir / f"{name}.parquet"
    chunks = path.with_name(f"{path.name}.chunks")
    shutil.rmtree(chunks, ignore_errors=True)  # a crash
    chunks.mkdir()
    for start in range(0, window_days, CHUNK_DAYS):
        end = min(first + timedelta(days=start + CHUNK_DAYS - 1), last)
        _trip_rows(reached, first + timedelta(days=start), end, line_of, known).sort(
            order[0]
        ).write_parquet(chunks / f"{start}.parquet", row_group_size=FAHRTEN_ROW_GROUP)
    rows = pl.scan_parquet(chunks / "*.parquet")
    key = pl.col(order[0])
    write_parts(
        path, (rows.filter(r).sort(*order) for r in key_ranges(rows, key)), FAHRTEN_ROW_GROUP
    )
    shutil.rmtree(chunks)
    height = pl.scan_parquet(path).select(pl.len()).collect().item()
    print(f"{path.name}: {height} rows, {path.stat().st_size / 1e6:.1f} MB")


def _trip_rows(
    files: list[Path], first: date, last: date, line_of: pl.DataFrame, known: pl.DataFrame
) -> pl.DataFrame:
    """The rows of `write_trips` for the trips of the days `first` to `last`, unsorted."""
    # The window is read first (the day filter is pushed into the scan), the rest runs on it: a
    # lazy plan over an empty window panics in Polars 2.0.0.
    window = pl.scan_parquet(files).filter(pl.col("day").is_between(first, last)).collect()
    window = window.unique(["trip", "num"], keep="first", maintain_order=True).with_columns(
        zug=pl.coalesce("zug", "name")  # a stop without a train type or number has no "{type} {nr}"
    )
    lines = (  # one row per trip: the line of its first stop
        window.group_by("trip")
        .agg(pl.col("name", "eva").sort_by("num").first())
        .join(line_of, on=["name", "eva"])
        .join(known, on="linie", how="semi")
        .select("trip", "linie")
    )
    out = window.drop("name").join(lines, on="trip")
    del window  # one full-size frame less during the select

    def minutes(time: str, since: pl.Expr) -> pl.Expr:
        return (pl.col(time) - since).dt.total_minutes().cast(pl.Int16)

    def delay(change: str, planned: str) -> pl.Expr:  # outside the plausible range = no change
        d = (pl.col(change) - pl.col(planned)).dt.total_minutes()
        return pl.when(d.is_between(PLAUSIBLE_MIN, PLAUSIBLE_MAX)).then(d).cast(pl.Int16)

    # Minutes instead of datetimes: a quarter of the size. Times count from the trip day's midnight
    # (past 1440 for a night trip); a delay is null without a change time (on time).
    midnight = pl.col("day").cast(pl.Datetime("us"))
    return out.select(
        "linie",
        "day",
        "trip",
        "zug",
        "num",
        "eva",
        minutes("arrival_planned_time", midnight).alias("an_plan"),
        delay("arrival_change_time", "arrival_planned_time").alias("an_delay"),
        minutes("departure_planned_time", midnight).alias("ab_plan"),
        delay("departure_change_time", "departure_planned_time").alias("ab_delay"),
        "arrival_is_canceled",
        "departure_is_canceled",
    )


def write_line_sections(
    data_dir: Path, dirs: list[Path], line_of: pl.DataFrame, line_ends: pl.DataFrame
) -> None:
    """Write `abschnitte.parquet` (the sections per line and month) and `linienweg.parquet` (the
    station order of each line, turned to the label's order), both only for the lines of
    `linien.parquet`. `line_of` is (name, eva, linie); a section finds its line by its first
    station, a pattern as well. `line_ends` is (linie, dest list), the label's end stations.
    shortcut: the axis comes from the newest month in which the line has routes; revisit if a
    route changes inside a period."""
    known = pl.read_parquet(data_dir / "linien.parquet").select("linie")

    def of_line(df: pl.DataFrame, first: str) -> pl.DataFrame:
        return df.join(line_of, left_on=["name", first], right_on=["name", "eva"]).join(
            known, on="linie", how="semi"
        )

    write_atomic(
        of_line(_read(dirs, "sections"), "from_eva")
        .select("linie", "from_eva", "to_eva", "month", "n", "minutes")
        .sort("linie", "month", "from_eva", "to_eva"),
        data_dir / "abschnitte.parquet",
    )
    patterns = of_line(
        _read(dirs, "routes").with_columns(first=pl.col("pattern").list.first()), "first"
    )
    newest = patterns.filter(pl.col("month") == pl.col("month").max().over("linie"))
    names = pl.read_parquet(data_dir / "stations.parquet").select("eva", "name")
    write_atomic(orient_axis(line_axis(newest), names, line_ends), data_dir / "linienweg.parquet")


def update(
    data_dir: Path,
    remote_months: Callable[[], list[str]],
    fetch: Callable[[str], Path],
    raw: RawSource | None = None,
    now: Callable[[], datetime] | None = None,
    gtfs: Callable[[Path], dict[str, Path]] | None = None,
) -> None:
    """`now` (aware) enables the partial current day from `raw`, written last: its downloads
    failing never keeps the complete days from being combined. `gtfs` (given `data/gtfs`, returns
    the feed files by name) enables the planner's tables: `replay.parquet` with the combine, the
    timetable tables after the partial day. A failed download or an unreadable feed prints and
    never stops the rest; a quality share below its threshold exits with 1 at the very end."""
    coords = data_dir / "coords.parquet"
    if not coords.exists():
        sys.exit(f"Missing {coords}: run `uv run python -m pipeline.coords` first")
    for month in remote_months():
        out = data_dir / "months" / month
        if _complete(out):
            print(f"{month}: skipped, already complete")
            continue
        print(f"{month}: processed, {process(fetch(month), month, out)}")
    if raw:
        update_days(data_dir, raw)
    combine(data_dir, replay=gtfs is not None)
    if raw and now:
        update_rest(data_dir, raw, now(), large_evas(data_dir))
    failed = update_gtfs(data_dir, gtfs, now() if now else datetime.now(UTC)) if gtfs else []
    if failed:  # last, so a failed check never keeps the rest from being written
        for line in failed:
            print(line)
        sys.exit(1)


def remote_months() -> list[str]:
    pattern = r"monthly_processed_data/data-(\d{4}-\d{2})\.parquet"
    files = list_repo_files(REPO, repo_type="dataset")
    return sorted(m[1] for f in files if (m := re.fullmatch(pattern, f)))


def main(argv: list[str]) -> None:
    if argv:
        sys.exit("usage: python -m pipeline.update")
    if not COORDS.exists():
        fetch_coords([])
    update(
        Path("data"),
        remote_months,
        lambda month: Path(download(month)),
        remote_source(),
        lambda: datetime.now(UTC),
        download_gtfs,
    )


if __name__ == "__main__":
    main(sys.argv[1:])
