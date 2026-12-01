import http.client
import io
import subprocess
import sys
import tempfile
import urllib.error
import zipfile
from datetime import UTC, date
from datetime import datetime as dt
from pathlib import Path

import polars as pl
import pytest

from pipeline import gtfs, live
from pipeline.gtfs import FEEDS, Match, build, download, matched_share, read_plan, update_gtfs
from tests.pipeline.test_live import IDENTITY_HEADER, JOB_CLIENT, Store
from tests.pipeline.test_live import store as store  # fixture: the fake blob container

TODAY = date(2026, 11, 12)  # a Thursday
NOW = dt(2026, 11, 12, 10, 0, tzinfo=UTC)

STATIONS = pl.DataFrame(
    {
        "eva": ["1", "2", "3", "4", "5"],
        "name": ["Alpha Hbf", "Beta", "Gamma", "Alpha Hbf", "Delta"],
        "lat": [50.0, 51.0, 52.0, 50.0, None],
        "lon": [7.0, 8.0, 9.0, 7.02, None],
    },
    schema={"eva": pl.String, "name": pl.String, "lat": pl.Float64, "lon": pl.Float64},
)

CALENDAR = "monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date,service_id"

# The long-distance feed. Stop 13 is in no station. The trips:
# t1  ICE 10, stops listed out of time order (the stop numbers run 7, 3, 5, 6), one unmapped
# t2  RE1, one mapped stop only
# t3  a bus route, t4 a route named SEV: no rail
# t5  a line without a short name, over midnight, on weekdays only
# t6  on a service that ended in October
FV = {
    "stops.txt": """stop_id,stop_name,stop_lat,stop_lon,parent_station,location_type
10,Alpha Hbf,50.0,7.0,,
11,Beta,51.0,8.0,,
12,Gamma,52.0,9.0,,
13,Nowhere,0.0,0.0,,
""",
    "routes.txt": """route_id,route_short_name,route_long_name,route_type
r1,ICE 10,,2
r2,RE1,,2
r3,Bus 5,,3
r4,SEV,,2
r5,,Regionalbahn Foo,2
""",
    "trips.txt": """route_id,service_id,trip_id
r1,s1,t1
r2,s2,t2
r3,s1,t3
r4,s1,t4
r5,s4,t5
r1,s3,t6
""",
    "stop_times.txt": """trip_id,arrival_time,departure_time,stop_id,stop_sequence
t1,08:00:00,08:05:00,10,7
t1,09:00:00,09:02:00,11,3
t1,09:30:00,09:31:00,13,6
t1,10:00:00,10:00:00,12,5
t2,08:00:00,08:00:00,10,1
t2,08:30:00,08:30:00,13,2
t3,08:00:00,08:00:00,10,1
t3,08:30:00,08:30:00,11,2
t4,08:00:00,08:00:00,10,1
t4,08:30:00,08:30:00,11,2
t5,23:50:00,24:00:00,11,1
t5,25:10:00,25:10:00,12,2
t6,08:00:00,08:00:00,10,1
t6,09:00:00,09:00:00,11,2
""",
    "calendar.txt": CALENDAR
    + """
1,1,1,1,1,1,1,20261101,20261130,s1
1,1,1,1,1,1,1,20261101,20261130,s2
1,1,1,1,1,1,1,20261001,20261031,s3
1,1,1,1,1,0,0,20261101,20261130,s4
""",
    "calendar_dates.txt": """service_id,exception_type,date
s1,2,20261115
s1,1,20261201
""",
}

# The regional feed: the same stop IDs and trip ID mean other things, a parent station groups two
# EVAs of Alpha, and there is no calendar_dates.txt.
RV = {
    "stops.txt": """stop_id,stop_name,stop_lat,stop_lon,parent_station,location_type
10,Beta,51.0,8.0,,
11,Gamma,52.0,9.0,,
21,Alpha Hbf,50.0,7.0,,1
22,Gleis 1,50.0,7.0,21,
23,Gleis 9,50.0,7.0199,21,
""",
    "routes.txt": """route_id,route_short_name,route_long_name,route_type
r1,RB 5,,2
r2,RE 9,,2
""",
    "trips.txt": """route_id,service_id,trip_id
r1,s1,t1
r2,s1,t2
""",
    "stop_times.txt": """trip_id,arrival_time,departure_time,stop_id,stop_sequence
t1,08:00:00,08:00:00,10,1
t1,08:30:00,08:30:00,11,2
t2,07:00:00,07:00:00,22,1
t2,07:20:00,07:20:00,23,2
t2,07:50:00,07:50:00,10,3
""",
    "calendar.txt": CALENDAR
    + """
1,1,1,1,1,1,1,20261101,20261130,s1
""",
}


def zipped(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


@pytest.fixture
def feeds(tmp_path: Path) -> dict[str, Path]:
    return {"fv": zipped(tmp_path / "fv.zip", FV), "rv": zipped(tmp_path / "rv.zip", RV)}


def days(*ranges: tuple[int, int]) -> list[date]:
    """The days of November 2026 in the inclusive ranges."""
    return [date(2026, 11, d) for first, last in ranges for d in range(first, last + 1)]


def test_the_trip_table_holds_the_line_the_category_and_the_dates(feeds):
    trips, _, _ = build(feeds, STATIONS, TODAY)
    assert trips.schema == {
        "fahrt": pl.Int32,
        "linie": pl.String,
        "kategorie": pl.String,
        "tage": pl.List(pl.Date),
        "weiter": pl.Int32,
    }
    assert trips["weiter"].null_count() == trips.height
    every_day = [*days((12, 14), (16, 30)), date(2026, 12, 1)]  # the 15th is removed
    weekdays = days((12, 13), (16, 20), (23, 27), (30, 30))  # Dec 1 is past the calendar's end
    assert trips.select("linie", "kategorie").rows() == [
        ("ICE 10", "fern"),
        ("Regionalbahn Foo", "regional"),
        ("RB 5", "regional"),
        ("RE 9", "regional"),
    ]
    assert trips["tage"].to_list() == [every_day, weekdays, days((12, 30)), days((12, 30))]


def test_fahrt_is_a_dense_id_over_both_feeds_even_where_trip_ids_repeat(feeds):
    trips, halte, _ = build(feeds, STATIONS, TODAY)
    assert trips["fahrt"].to_list() == [0, 1, 2, 3]
    assert halte["fahrt"].unique().sort().to_list() == [0, 1, 2, 3]
    # trip t1 of the long-distance feed and trip t1 of the regional feed stay two trips
    assert halte.filter(pl.col("fahrt") == 0)["eva"].to_list() == ["1", "2", "3"]
    assert halte.filter(pl.col("fahrt") == 2)["eva"].to_list() == ["2", "3"]


def test_the_stop_table_holds_mapped_stops_in_time_order_with_minutes_since_midnight(feeds):
    _, halte, _ = build(feeds, STATIONS, TODAY)
    assert halte.schema == {
        "fahrt": pl.Int32,
        "eva": pl.String,
        "gruppe": pl.String,
        "an": pl.Int16,
        "ab": pl.Int16,
    }
    assert halte.filter(pl.col("fahrt") == 0).select("eva", "an", "ab").rows() == [
        ("1", None, 485),  # 08:05, the unmapped stop at 09:30 is gone
        ("2", 540, 542),
        ("3", 600, None),
    ]
    assert halte.filter(pl.col("fahrt") == 1).select("eva", "an", "ab").rows() == [
        ("2", None, 1440),  # 24:00:00
        ("3", 1510, None),  # 25:10:00
    ]
    assert halte.select("fahrt").to_series().is_sorted()


def test_a_trip_with_fewer_than_two_mapped_stops_is_in_neither_table(feeds):
    trips, halte, _ = build(feeds, STATIONS, TODAY)
    # t2 of the long-distance feed has one mapped stop, t6 has no day left
    assert "RE1" not in trips["linie"].to_list()
    assert trips.height == 4
    assert halte.group_by("fahrt").len().select(pl.col("len").min()).item() >= 2


def test_bus_routes_and_trips_without_a_day_are_left_out(feeds):
    trips, _, _ = build(feeds, STATIONS, TODAY)
    assert "Bus 5" not in trips["linie"].to_list()
    assert "SEV" not in trips["linie"].to_list()
    assert trips.filter(pl.col("linie") == "ICE 10").height == 1  # not t6 on the ended service


def test_the_dates_start_today_and_end_with_each_feeds_own_last_day(feeds):
    trips, _, _ = build(feeds, STATIONS, date(2026, 11, 29))
    by_line = dict(zip(trips["linie"], trips["tage"].to_list(), strict=True))
    assert by_line["ICE 10"] == [date(2026, 11, 29), date(2026, 11, 30), date(2026, 12, 1)]
    assert by_line["RB 5"] == [date(2026, 11, 29), date(2026, 11, 30)]
    assert by_line["Regionalbahn Foo"] == [date(2026, 11, 30)]  # weekdays only


def test_the_groups_follow_the_parent_stations_of_each_feed(feeds):
    _, halte, _ = build(feeds, STATIONS, TODAY)
    gruppen = dict(zip(halte["eva"], halte["gruppe"], strict=True))
    # 1 and 4 hang under one parent station of the regional feed; the others are their own group
    assert gruppen == {"1": "1", "4": "1", "2": "2", "3": "3"}


def test_the_summary_names_the_mapped_share_the_trips_and_the_dates(feeds):
    _, _, summary = build(feeds, STATIONS, TODAY)
    # 13 stop times of rail trips that run in the horizon, 11 of them map
    assert (
        summary == "gtfs: 84.6 % of 13 stop times mapped, 4 trips, dates 2026-11-12 to 2026-12-01"
    )


def test_a_feed_that_ended_before_today_gives_empty_tables(feeds):
    trips, halte, summary = build(feeds, STATIONS, date(2027, 1, 1))
    assert trips.height == halte.height == 0
    assert trips.schema["tage"] == pl.List(pl.Date)
    assert halte.schema["an"] == pl.Int16
    assert summary == "gtfs: 0.0 % of 0 stop times mapped, 0 trips, dates none"


def mini_feed(*trips: tuple[str, str, str, list[tuple[str, str]]]) -> dict[str, str]:
    """A feed over the stops of FV (10 Alpha, 11 Beta, 12 Gamma) with the lines RE 1 (r1) and
    RE 2 (r2), every day (s1), weekdays (s2) or weekends (s3). A trip is (id, route, service,
    [(stop, time)])."""
    stop_times = "".join(
        f"{trip},{at}:00,{at}:00,{stop},{n}\n"
        for trip, _, _, stops in trips
        for n, (stop, at) in enumerate(stops, start=1)
    )
    return {
        "stops.txt": FV["stops.txt"],
        "routes.txt": "route_id,route_short_name,route_long_name,route_type\n"
        "r1,RE 1,,2\nr2,RE 2,,2\n",
        "trips.txt": "route_id,service_id,trip_id\n"
        + "".join(f"{r},{s},{t}\n" for t, r, s, _ in trips),
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        + stop_times,
        "calendar.txt": CALENDAR
        + "\n1,1,1,1,1,1,1,20261101,20261130,s1\n1,1,1,1,1,0,0,20261101,20261130,s2\n"
        "0,0,0,0,0,1,1,20261101,20261130,s3\n",
    }


def weiter_of(tmp_path: Path, *trips: tuple[str, str, str, list[tuple[str, str]]]) -> list:
    """The `weiter` column of the trips, which `fahrt` numbers in the order of their IDs."""
    feeds = {"fv": zipped(tmp_path / "fv.zip", mini_feed(*trips))}
    return build(feeds, STATIONS, TODAY)[0]["weiter"].to_list()


def split_train(second: str = "09:01", **second_trip: str) -> list:
    """A train over Alpha, Beta (09:00) and Gamma, cut at Beta into two trips."""
    route, service = second_trip.get("route", "r1"), second_trip.get("service", "s1")
    return [
        ("t1", "r1", "s1", [("10", "08:00"), ("11", "09:00")]),
        ("t2", route, service, [("11", second), ("12", "10:00")]),
    ]


def test_a_train_split_at_one_stop_links_its_first_trip_to_the_second(tmp_path):
    assert weiter_of(tmp_path, *split_train()) == [1, None]


def test_the_trips_may_meet_in_the_same_minute_but_not_four_minutes_apart(tmp_path):
    assert weiter_of(tmp_path, *split_train("09:00")) == [1, None]
    assert weiter_of(tmp_path, *split_train("09:03")) == [1, None]
    assert weiter_of(tmp_path, *split_train("09:04")) == [None, None]
    assert weiter_of(tmp_path, *split_train("08:59")) == [None, None]


def test_trips_with_overlapping_days_link(tmp_path):
    assert weiter_of(tmp_path, *split_train(service="s2")) == [1, None]  # every day, weekdays


def test_trips_with_disjoint_days_do_not_link(tmp_path):
    (t1, route, _, stops), second = split_train(service="s3")
    assert weiter_of(tmp_path, (t1, route, "s2", stops), second) == [
        None,
        None,
    ]  # weekdays, weekends


def test_trips_of_another_line_do_not_link(tmp_path):
    assert weiter_of(tmp_path, *split_train(route="r2")) == [None, None]


def test_a_turnaround_next_to_a_real_continuation_does_not_block_it(tmp_path):
    back = ("t3", "r1", "s1", [("11", "09:02"), ("10", "10:00")])
    assert weiter_of(tmp_path, *split_train(), back) == [1, None, None]


def test_two_candidates_on_either_side_give_no_link(tmp_path):
    second = [("11", "09:01"), ("12", "10:00")]
    assert weiter_of(
        tmp_path, split_train()[0], ("t2", "r1", "s1", second), ("t3", "r1", "s1", second)
    ) == [None, None, None]
    first = [("10", "08:00"), ("11", "09:00")]
    assert weiter_of(
        tmp_path, ("t1", "r1", "s1", first), ("t2", "r1", "s1", first), split_train()[1]
    ) == [None, None, None]


def test_a_trip_that_runs_back_over_a_station_of_the_first_gives_no_link(tmp_path):
    back = ("t2", "r1", "s1", [("11", "09:01"), ("10", "10:00")])
    assert weiter_of(tmp_path, split_train()[0], back) == [None, None]


def test_trips_of_two_feeds_do_not_link(tmp_path):
    first, second = split_train()
    feeds = {
        "fv": zipped(tmp_path / "fv.zip", mini_feed(first)),
        "rv": zipped(tmp_path / "rv.zip", mini_feed(second)),
    }
    assert build(feeds, STATIONS, TODAY)[0]["weiter"].to_list() == [None, None]


def test_download_writes_the_zips_and_leaves_other_files_alone(tmp_path):
    sources = {"fv": zipped(tmp_path / "a.zip", FV), "rv": zipped(tmp_path / "b.zip", RV)}
    out = tmp_path / "data" / "gtfs"
    out.mkdir(parents=True)
    (out / "nv.zip").write_bytes(b"keep")
    paths = download(out, {name: p.as_uri() for name, p in sources.items()})
    assert paths == {"fv": out / "fv.zip", "rv": out / "rv.zip"}
    assert (out / "fv.zip").read_bytes() == sources["fv"].read_bytes()
    assert (out / "nv.zip").read_bytes() == b"keep"
    assert sorted(p.name for p in out.iterdir()) == ["fv.zip", "nv.zip", "rv.zip"]


def test_the_default_feeds_are_the_free_long_distance_and_regional_ones():
    assert FEEDS == {
        "fv": "https://download.gtfs.de/germany/fv_free/latest.zip",
        "rv": "https://download.gtfs.de/germany/rv_free/latest.zip",
    }


def test_a_failed_download_keeps_the_zips_already_there(tmp_path):
    out = tmp_path / "gtfs"
    out.mkdir()
    (out / "fv.zip").write_bytes(b"old")
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"this is no zip file")
    with pytest.raises(OSError):
        download(out, {"fv": broken.as_uri()})
    with pytest.raises(OSError):
        download(out, {"fv": (tmp_path / "missing.zip").as_uri()})
    assert (out / "fv.zip").read_bytes() == b"old"
    assert [p.name for p in out.iterdir()] == ["fv.zip"]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    STATIONS.write_parquet(d / "stations.parquet")
    return d


def fake_download():
    def fetch(directory: Path) -> dict[str, Path]:
        directory.mkdir(exist_ok=True)
        return {"fv": zipped(directory / "fv.zip", FV), "rv": zipped(directory / "rv.zip", RV)}

    return fetch


def test_update_gtfs_writes_both_plan_tables_and_prints_the_summary(data_dir, capsys):
    update_gtfs(data_dir, fake_download(), NOW)
    assert pl.read_parquet(data_dir / "plan_fahrten.parquet").height == 4
    assert pl.read_parquet(data_dir / "plan_halte.parquet").height == 10
    assert "gtfs: 84.6 % of 13 stop times mapped, 4 trips" in capsys.readouterr().out
    assert not list(data_dir.glob("*.tmp"))


def test_today_is_the_berlin_date(data_dir):
    # 23:30 UTC on the 11th is 00:30 on the 12th in Berlin
    update_gtfs(data_dir, fake_download(), dt(2026, 11, 11, 23, 30, tzinfo=UTC))
    tage = pl.read_parquet(data_dir / "plan_fahrten.parquet")["tage"]
    assert min(d[0] for d in tage.to_list()) == date(2026, 11, 12)


def test_a_failed_download_prints_and_keeps_the_tables_of_the_last_run(data_dir, capsys):
    update_gtfs(data_dir, fake_download(), NOW)
    before = (data_dir / "plan_fahrten.parquet").read_bytes()

    def failing(_: Path) -> dict[str, Path]:
        raise OSError("no network")

    update_gtfs(data_dir, failing, NOW)
    assert (data_dir / "plan_fahrten.parquet").read_bytes() == before
    assert "gtfs: download failed (no network)" in capsys.readouterr().out


def feed_with(tmp_path: Path, **replaced: str) -> dict[str, Path]:
    """The long-distance feed with some of its files replaced."""
    return {"fv": zipped(tmp_path / "x.zip", FV | {f"{n}.txt": t for n, t in replaced.items()})}


def test_only_rail_route_types_are_kept(tmp_path):
    other = "r6,STR 1,,0\nr7,ICE 99,,101\nr8,BUS 7,,700\n"  # a tram, extended rail, extended bus
    two_stops = "".join(
        f"{t},08:00:00,08:00:00,10,1\n{t},09:00:00,09:00:00,11,2\n" for t in ("t7", "t8", "t9")
    )
    feeds = feed_with(
        tmp_path,
        routes=FV["routes.txt"] + other,
        trips=FV["trips.txt"] + "r6,s1,t7\nr7,s1,t8\nr8,s1,t9\n",
        stop_times=FV["stop_times.txt"] + two_stops,
    )
    trips, _, _ = build(feeds, STATIONS, TODAY)
    assert sorted(trips["linie"]) == ["ICE 10", "ICE 99", "Regionalbahn Foo"]


def test_optional_columns_may_be_absent(tmp_path):
    feeds = feed_with(
        tmp_path,
        routes="route_id,route_type\nr1,2\nr5,2\n",
        stops=FV["stops.txt"].replace("parent_station,", "").replace(",,\n", ",\n"),
    )
    trips, halte, _ = build(feeds, STATIONS, TODAY)
    assert trips["linie"].to_list() == ["", ""]
    assert trips["kategorie"].to_list() == ["regional", "regional"]
    assert halte.height > 0


def test_a_feed_without_a_required_column_skips_the_step_and_keeps_the_tables(data_dir, capsys):
    update_gtfs(data_dir, fake_download(), NOW)
    before = (data_dir / "plan_halte.parquet").read_bytes()

    def broken(directory: Path) -> dict[str, Path]:
        return {"fv": zipped(directory / "fv.zip", FV | {"routes.txt": "route_id\nr1\n"})}

    assert update_gtfs(data_dir, broken, NOW) == []
    assert (data_dir / "plan_halte.parquet").read_bytes() == before
    assert "gtfs: skipped (ColumnNotFoundError" in capsys.readouterr().out


def write_rows(path: Path, rows: list[tuple[str, date, str, int | None, int | None]]) -> Path:
    """Replay rows (eva, day, trip, ab_plan, an_plan) as a parquet file."""
    schema = {
        "eva": pl.String,
        "day": pl.Date,
        "trip": pl.String,
        "ab_plan": pl.Int16,
        "an_plan": pl.Int16,
    }
    pl.DataFrame(rows, schema=schema, orient="row").write_parquet(path)
    return path


def write_replay(path: Path) -> Path:
    """The replay stops of a trip on Thursday 5 November that fits the ICE 10 of the mini feeds
    and one on Wednesday the 4th that fits the RE 9, two workdays before TODAY, and one that fits
    the late regional trip but ran on Sunday the 8th, a day of another day type."""
    return write_rows(
        path,
        [
            ("1", date(2026, 11, 5), "x1", 485, None),
            ("3", date(2026, 11, 5), "x1", None, 600),
            ("1", date(2026, 11, 4), "x2", 420, None),
            ("2", date(2026, 11, 4), "x2", None, 470),
            ("2", date(2026, 11, 8), "x3", 1440, None),
            ("3", date(2026, 11, 8), "x3", None, 1510),
        ],
    )


def test_the_matched_share_counts_the_trips_of_the_first_day_found_on_its_sample_days(
    feeds, tmp_path
):
    plan = read_plan(feeds, STATIONS, TODAY)
    assert matched_share(plan, write_replay(tmp_path / "replay.parquet")) == Match(
        50.0, 4, date(2026, 11, 12), 2
    )


# The legs of the four trips of the mini feeds on a workday, as replay stops: (board, alight)
ICE_10 = (("1", 485, None), ("3", None, 600))
FOO = (("2", 1440, None), ("3", None, 1510))
RB_5 = (("2", 480, None), ("3", None, 510))
RE_9 = (("1", 420, None), ("2", None, 470))


def ran(trip: str, legs: tuple[tuple[str, int | None, int | None], ...], *days: date):
    """The replay rows of a past trip with these stops on each of the days."""
    return [(eva, day, f"{trip}-{day}", ab, an) for day in days for eva, ab, an in legs]


def test_a_trip_found_only_on_an_older_sample_day_counts_as_matched(feeds, tmp_path):
    # the ICE 10 ran on Monday 19 October only, weeks before the newest Thursday (the 5th)
    replay = write_rows(
        tmp_path / "replay.parquet",
        ran("ice", ICE_10, date(2026, 10, 19)) + ran("re", RE_9, date(2026, 11, 5)),
    )
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(50.0, 4, TODAY, 2)


def test_a_trip_found_only_on_days_of_another_day_type_is_not_matched(feeds, tmp_path):
    # Thursday the 12th is a workday: Saturday, Sunday and Ascension Day (a Thursday holiday,
    # which counts as a Sunday) are not in its sample, nor is the day itself
    other = [date(2026, 11, 7), date(2026, 11, 8), date(2026, 5, 14), TODAY]
    replay = write_rows(
        tmp_path / "replay.parquet",
        ran("ice", ICE_10, *other) + ran("re", RE_9, date(2026, 11, 5)),
    )
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(25.0, 4, TODAY, 1)


def test_a_replay_table_without_a_sample_day_matches_no_trip(feeds, tmp_path):
    replay = write_rows(tmp_path / "replay.parquet", ran("ice", ICE_10, date(2026, 11, 7)))
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(0.0, 4, TODAY, 0)


def test_the_matched_share_is_over_the_union_of_the_sample_days(feeds, tmp_path):
    # the ICE 10 on two days counts once, the others on one day each, the RB 5 on none
    rows = (
        ran("ice", ICE_10, date(2026, 10, 29), date(2026, 11, 5))
        + ran("foo", FOO, date(2026, 10, 29))
        + ran("re", RE_9, date(2026, 10, 22))
    )
    replay = write_rows(tmp_path / "replay.parquet", rows)
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(75.0, 4, TODAY, 3)


@pytest.mark.parametrize("extra_row", [False, True])
def test_an_old_replay_table_is_matched_on_all_its_sample_days(feeds, tmp_path, extra_row):
    # the table ends two weeks before the feed's first day, Thursday the 19th; a later Monday row
    # adds a sample day on which nothing matches
    replay = write_replay(tmp_path / "replay.parquet")
    if extra_row:
        monday = pl.DataFrame(
            [("2", date(2026, 11, 9), "x9", 480, 500)],
            schema=pl.read_parquet(replay).schema,
            orient="row",
        )
        pl.concat([pl.read_parquet(replay), monday]).write_parquet(replay)
    plan = read_plan(feeds, STATIONS, date(2026, 11, 19))
    assert matched_share(plan, replay) == Match(50.0, 4, date(2026, 11, 19), 3 if extra_row else 2)


def test_the_matched_share_is_none_without_trips_or_without_a_replay_table(feeds, tmp_path):
    replay = write_replay(tmp_path / "replay.parquet")
    plan = read_plan(feeds, STATIONS, TODAY)
    assert matched_share(plan, tmp_path / "missing.parquet") is None
    over = read_plan(feeds, STATIONS, date(2027, 1, 1))
    assert matched_share(over, replay) is None


# A second Beta, EVA 0, 220 m from EVA 2: the feeds' stops map to 2, both are one group
SIBLING_STATIONS = pl.concat(
    [
        STATIONS,
        pl.DataFrame(
            {"eva": ["0"], "name": ["Beta"], "lat": [51.002], "lon": [8.0]}, schema=STATIONS.schema
        ),
    ]
)


def test_the_group_table_holds_every_station_and_the_stop_table_takes_its_groups(feeds):
    plan = read_plan(feeds, SIBLING_STATIONS, TODAY)
    assert plan.gruppen.schema == {"eva": pl.String, "gruppe": pl.String}
    # 1 and 4 by the parent station, 0 and 2 by the name; 5 has no position
    assert plan.gruppen.rows() == [
        ("0", "0"),
        ("1", "1"),
        ("2", "0"),
        ("3", "3"),
        ("4", "1"),
        ("5", "5"),
    ]
    gruppen = dict(zip(plan.halte["eva"], plan.halte["gruppe"], strict=True))
    assert gruppen == {"1": "1", "4": "1", "2": "0", "3": "3"}


def test_the_matched_share_finds_a_trip_at_a_sibling_eva(feeds, tmp_path):
    # our RE 9 runs from 1 at 07:00 to the second Beta at 07:50, the feed's from 1 to 2
    replay = tmp_path / "replay.parquet"
    pl.DataFrame(
        [("1", date(2026, 11, 5), "x2", 420, None), ("0", date(2026, 11, 5), "x2", None, 470)],
        schema={
            "eva": pl.String,
            "day": pl.Date,
            "trip": pl.String,
            "ab_plan": pl.Int16,
            "an_plan": pl.Int16,
        },
        orient="row",
    ).write_parquet(replay)
    sibling = read_plan(feeds, SIBLING_STATIONS, TODAY)
    assert matched_share(sibling, replay) == Match(25.0, 4, TODAY, 1)
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(0.0, 4, TODAY, 1)


def test_update_gtfs_writes_the_group_table_next_to_the_plan_tables(data_dir):
    update_gtfs(data_dir, fake_download(), NOW)
    gruppen = pl.read_parquet(data_dir / "gruppen.parquet")
    assert gruppen.rows() == [("1", "1"), ("2", "2"), ("3", "3"), ("4", "1"), ("5", "5")]
    assert not list(data_dir.glob("*.tmp"))


def test_the_summary_line_holds_both_shares(data_dir, capsys):
    write_replay(data_dir / "replay.parquet")
    update_gtfs(data_dir, fake_download(), NOW)
    assert (
        "gtfs: 84.6 % of 13 stop times mapped, 4 trips, dates 2026-11-12 to 2026-12-01, "
        "50.0 % of 4 trips on 2026-11-12 found in a sample of 2 days" in capsys.readouterr().out
    )


def test_a_share_below_its_threshold_is_flagged_and_one_above_passes(data_dir, monkeypatch):
    write_replay(data_dir / "replay.parquet")
    monkeypatch.setattr("pipeline.gtfs.MAPPED_MIN", 80.0)
    monkeypatch.setattr("pipeline.gtfs.MATCHED_MIN", 45.0)
    assert update_gtfs(data_dir, fake_download(), NOW) == []
    monkeypatch.setattr("pipeline.gtfs.MAPPED_MIN", 90.0)
    monkeypatch.setattr("pipeline.gtfs.MATCHED_MIN", 60.0)
    assert update_gtfs(data_dir, fake_download(), NOW) == [
        "GTFS check FAILED: mapped share 84.6 below 90.0",
        "GTFS check FAILED: matched share 50.0 below 60.0",
    ]


def test_a_weekend_day_has_its_own_lower_matched_threshold_and_a_holiday_counts_as_a_sunday():
    wednesday, saturday, sunday = date(2026, 11, 18), date(2026, 11, 21), date(2026, 11, 22)
    christmas = date(2026, 12, 25)  # a Friday
    assert gtfs.matched_min(wednesday) == gtfs.MATCHED_MIN
    assert gtfs.matched_min(saturday) < gtfs.MATCHED_MIN
    assert gtfs.matched_min(sunday) < gtfs.MATCHED_MIN
    assert gtfs.matched_min(christmas) == gtfs.matched_min(sunday)


def test_the_matched_share_is_checked_against_the_threshold_of_its_day_type(data_dir, monkeypatch):
    write_replay(data_dir / "replay.parquet")  # 50.0 % on Thursday 2026-11-12
    monkeypatch.setattr(gtfs, "MAPPED_MIN", 80.0)
    monkeypatch.setattr(gtfs, "MATCHED_MIN", 60.0)
    assert update_gtfs(data_dir, fake_download(), NOW) == [
        "GTFS check FAILED: matched share 50.0 below 60.0"
    ]
    monkeypatch.setattr(gtfs, "MATCHED_MIN_WEEKEND", {"samstag": 45.0, "sonntag": 45.0})
    monkeypatch.setattr(gtfs, "day_type", lambda day: "samstag")
    assert update_gtfs(data_dir, fake_download(), NOW) == []


def test_a_train_that_misses_the_alight_group_matches_no_trip(feeds, tmp_path):
    replay = tmp_path / "replay.parquet"
    pl.DataFrame(
        [("1", date(2026, 11, 6), "x1", 485, 600)],
        schema={
            "eva": pl.String,
            "day": pl.Date,
            "trip": pl.String,
            "ab_plan": pl.Int16,
            "an_plan": pl.Int16,
        },
        orient="row",
    ).write_parquet(replay)
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(
        0.0, 4, date(2026, 11, 12), 1
    )


def test_a_route_name_of_digits_with_an_optional_n_is_long_distance(tmp_path):
    # the regional feed files EC, TGV and Nightjet under names like these
    names = ["27", "82", "90N", "RE1", "N27", "S 4"]
    routes = "route_id,route_short_name,route_long_name,route_type\n"
    routes += "".join(f"q{i},{name},,2\n" for i, name in enumerate(names))
    trips = "route_id,service_id,trip_id\n"
    trips += "".join(f"q{i},s1,u{i}\n" for i in range(len(names)))
    times = "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
    times += "".join(
        f"u{i},08:00:00,08:00:00,10,1\nu{i},09:00:00,09:00:00,11,2\n" for i in range(len(names))
    )
    feeds = feed_with(tmp_path, routes=routes, trips=trips, stop_times=times)
    trips_table, _, _ = build(feeds, STATIONS, TODAY)
    assert dict(zip(trips_table["linie"], trips_table["kategorie"], strict=True)) == {
        "27": "fern",
        "82": "fern",
        "90N": "fern",
        "RE1": "regional",
        "N27": "regional",
        "S 4": "regional",
    }


@pytest.mark.parametrize(
    "error", [http.client.IncompleteRead(b"cut off"), http.client.BadStatusLine("")]
)
def test_a_download_that_fails_in_any_way_prints_and_skips_the_step(data_dir, capsys, error):
    def failing(_: Path) -> dict[str, Path]:
        raise error

    assert update_gtfs(data_dir, failing, NOW) == []
    assert "gtfs: download failed (" in capsys.readouterr().out
    assert not (data_dir / "plan_fahrten.parquet").exists()


# The job on Azure: `python -m pipeline.gtfs` with DATA_URL set works in an empty folder, pulls the
# stations and the replay table from the blob container and pushes the three plan files back.
PLAN_FILES = ["plan_fahrten.parquet", "plan_halte.parquet", "gruppen.parquet"]


def seeded(blobs: Store, tmp_path: Path) -> Store:
    """The container as the collector and the upload leave it: the stations and the replay table."""
    STATIONS.write_parquet(tmp_path / "stations.parquet")
    blobs.blobs["stations.parquet"] = (tmp_path / "stations.parquet").read_bytes()
    blobs.blobs["replay.parquet"] = write_replay(tmp_path / "replay.parquet").read_bytes()
    return blobs


@pytest.fixture
def passing(monkeypatch):
    """The thresholds under the mini feeds' shares (84.6 % mapped, 50.0 % matched)."""
    monkeypatch.setattr(gtfs, "MAPPED_MIN", 80.0)
    monkeypatch.setattr(gtfs, "MATCHED_MIN", 45.0)


def run_job(fetch=None, now=NOW) -> None:
    gtfs.main([], fetch=fetch or fake_download(), now=lambda: now)


def test_the_job_pushes_the_three_plan_files_and_nothing_else(tmp_path, store, capsys, passing):
    blobs, _ = store
    seeded(blobs, tmp_path)
    run_job()
    assert blobs.writes == [("PUT", name) for name in PLAN_FILES]
    assert pl.read_parquet(io.BytesIO(blobs.blobs["plan_fahrten.parquet"])).height == 4
    assert pl.read_parquet(io.BytesIO(blobs.blobs["plan_halte.parquet"])).height == 10
    assert pl.read_parquet(io.BytesIO(blobs.blobs["gruppen.parquet"])).height == 5
    # the token is the job's own identity's, asked for before any feed is fetched
    assert [t["client_id"] for t in blobs.tokens] == [JOB_CLIENT]
    assert blobs.tokens[0]["header"] == IDENTITY_HEADER
    assert "GTFS check FAILED" not in capsys.readouterr().out


def test_the_job_logs_one_line_with_both_shares_the_trips_and_the_dates(
    tmp_path, store, capsys, passing
):
    seeded(store[0], tmp_path)
    run_job()
    lines = [x for x in capsys.readouterr().out.splitlines() if x.startswith("gtfs:")]
    assert lines == [
        "gtfs: 84.6 % of 13 stop times mapped, 4 trips, dates 2026-11-12 to 2026-12-01, "
        "50.0 % of 4 trips on 2026-11-12 found in a sample of 2 days"
    ]


def test_a_share_below_its_threshold_pushes_nothing_keeps_yesterday_and_exits_1(
    tmp_path, store, capsys, monkeypatch
):
    blobs, _ = store
    seeded(blobs, tmp_path)
    blobs.blobs["plan_fahrten.parquet"] = b"yesterday"
    monkeypatch.setattr(gtfs, "MATCHED_MIN", 60.0)
    with pytest.raises(SystemExit) as stop:
        run_job()
    assert stop.value.code == 1
    assert blobs.writes == []
    assert blobs.blobs["plan_fahrten.parquet"] == b"yesterday"
    assert "GTFS check FAILED: matched share 50.0 below 60.0" in capsys.readouterr().out


@pytest.mark.parametrize("missing", ["stations.parquet", "replay.parquet"])
def test_a_missing_input_in_the_container_stops_the_job_before_the_download(
    tmp_path, store, missing
):
    blobs, _ = store
    seeded(blobs, tmp_path)
    del blobs.blobs[missing]
    asked: list[Path] = []

    def fetch(directory: Path) -> dict[str, Path]:
        asked.append(directory)
        return {}

    with pytest.raises(SystemExit, match=f"{missing} is not in the container"):
        run_job(fetch)
    assert asked == [] and blobs.writes == []


def test_a_failed_download_ends_the_job_with_exit_1_and_pushes_nothing(tmp_path, store, capsys):
    blobs, _ = store
    seeded(blobs, tmp_path)

    def failing(_: Path) -> dict[str, Path]:
        raise OSError("no network")

    with pytest.raises(SystemExit) as stop:
        run_job(failing)
    assert stop.value.code == 1
    assert blobs.writes == []
    assert "gtfs: download failed (no network)" in capsys.readouterr().out


def test_an_unreachable_identity_endpoint_ends_the_job_before_the_download(
    tmp_path, store, monkeypatch
):
    blobs, _ = store
    seeded(blobs, tmp_path)
    monkeypatch.setenv("IDENTITY_ENDPOINT", "http://127.0.0.1:9/msi")  # nothing listens there

    def fetch(_: Path) -> dict[str, Path]:
        raise AssertionError("downloaded")

    with pytest.raises(SystemExit, match="^token failed: "):
        run_job(fetch)
    assert blobs.writes == []


def test_a_failed_pull_ends_the_job_with_one_line_and_pushes_nothing(tmp_path, store):
    blobs, _ = store
    seeded(blobs, tmp_path)
    blobs.broken.add("stations.parquet")
    with pytest.raises(SystemExit, match="download failed: stations.parquet: HTTP 500"):
        run_job()
    assert blobs.writes == []


def test_without_data_url_the_step_runs_on_the_data_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DATA_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    STATIONS.write_parquet(tmp_path / "data" / "stations.parquet")
    run_job()
    assert pl.read_parquet(tmp_path / "data" / "plan_fahrten.parquet").height == 4
    assert sorted(p.name for p in (tmp_path / "data").glob("*.parquet")) == sorted(
        [*PLAN_FILES, "stations.parquet"]
    )
    assert capsys.readouterr().out.startswith("gtfs: 84.6 % of 13 stop times mapped")


def test_without_data_url_a_share_below_its_threshold_exits_1(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DATA_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    STATIONS.write_parquet(tmp_path / "data" / "stations.parquet")
    monkeypatch.setattr(gtfs, "MAPPED_MIN", 90.0)
    with pytest.raises(SystemExit) as stop:
        run_job()
    assert stop.value.code == 1
    assert "GTFS check FAILED: mapped share 84.6 below 90.0" in capsys.readouterr().out


def flaky_put(monkeypatch, fails: set[int], name: str | None = None) -> list[str]:
    """Fail the PUTs with these 1-based numbers (all PUTs of `name` when given) with HTTP 503;
    returns the names asked for."""
    real, asked = live._blob, []

    def blob(method: str, url: str, token: str, body: bytes | None = None) -> bytes:
        if method == "PUT":
            asked.append(url.rsplit("/", 1)[1])
            if len(asked) in fails or asked[-1] == name:
                raise urllib.error.HTTPError(url, 503, "busy", None, None)  # type: ignore[arg-type]
        return real(method, url, token, body)

    monkeypatch.setattr(live, "_blob", blob)
    return asked


def test_a_transient_failed_put_is_retried_with_the_whole_push(
    tmp_path, store, monkeypatch, passing
):
    blobs, _ = store
    seeded(blobs, tmp_path)
    asked = flaky_put(monkeypatch, {2})  # the second file fails once
    run_job()
    assert len(asked) == 5  # the first file, the failed one, then all three again
    assert [n for _, n in blobs.writes[-3:]] == PLAN_FILES
    assert sorted(set(n for _, n in blobs.writes)) == sorted(PLAN_FILES)


def test_a_put_that_keeps_failing_exits_1_after_one_retry(tmp_path, store, monkeypatch, passing):
    seeded(store[0], tmp_path)
    asked = flaky_put(monkeypatch, set(), "plan_halte.parquet")
    with pytest.raises(SystemExit, match="blob sync failed: plan_halte.parquet: HTTP 503"):
        run_job()
    assert asked.count("plan_halte.parquet") == 2


@pytest.mark.parametrize("failing", [False, True])
def test_the_job_leaves_nothing_in_the_temporary_folder(
    tmp_path, store, monkeypatch, passing, failing
):
    seeded(store[0], tmp_path)
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    if failing:
        monkeypatch.setattr(gtfs, "MATCHED_MIN", 60.0)
        with pytest.raises(SystemExit):
            run_job()
    else:
        run_job()
    assert list(temp.iterdir()) == []


def test_arguments_are_refused():
    with pytest.raises(SystemExit, match="usage: python -m pipeline.gtfs"):
        gtfs.main(["--now"])


def test_the_job_imports_without_the_download_library():
    """The API image leaves the `pipeline` dependency group (huggingface-hub) out."""
    code = "import sys; sys.modules['huggingface_hub'] = None; import pipeline.gtfs"
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
