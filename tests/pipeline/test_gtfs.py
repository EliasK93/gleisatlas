import http.client
import zipfile
from datetime import UTC, date
from datetime import datetime as dt
from pathlib import Path

import polars as pl
import pytest

from pipeline.gtfs import FEEDS, Match, build, download, matched_share, read_plan, update_gtfs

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
    }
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


def write_replay(path: Path) -> Path:
    """The replay stops of two trips on 5 November (the Thursday a week before TODAY) that fit
    the ICE 10 and the RE 9 of the mini feeds, and one that fits the late RE trip but ran on the
    4th."""
    rows = [
        ("1", date(2026, 11, 5), "x1", 485, None),
        ("3", date(2026, 11, 5), "x1", None, 600),
        ("1", date(2026, 11, 5), "x2", 420, None),
        ("2", date(2026, 11, 5), "x2", None, 470),
        ("2", date(2026, 11, 4), "x3", 1440, None),
        ("3", date(2026, 11, 4), "x3", None, 1510),
    ]
    schema = {
        "eva": pl.String,
        "day": pl.Date,
        "trip": pl.String,
        "ab_plan": pl.Int16,
        "an_plan": pl.Int16,
    }
    pl.DataFrame(rows, schema=schema, orient="row").write_parquet(path)
    return path


def test_the_matched_share_counts_the_trips_of_the_first_day_found_a_week_earlier(feeds, tmp_path):
    plan = read_plan(feeds, STATIONS, TODAY)
    assert matched_share(plan, write_replay(tmp_path / "replay.parquet")) == Match(
        50.0, 4, date(2026, 11, 12)
    )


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
    assert matched_share(read_plan(feeds, SIBLING_STATIONS, TODAY), replay) == Match(25.0, 4, TODAY)
    assert matched_share(read_plan(feeds, STATIONS, TODAY), replay) == Match(0.0, 4, TODAY)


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
        "50.0 % of 4 trips on 2026-11-12 matched a week earlier" in capsys.readouterr().out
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


def test_nothing_in_the_replay_a_week_earlier_matches_no_trip(feeds, tmp_path):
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
        0.0, 4, date(2026, 11, 12)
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
