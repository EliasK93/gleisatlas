import logging
import os
from datetime import date

import polars as pl
import pytest
from fastapi.testclient import TestClient

from backend import main
from tests.conftest import write_monate, write_tage

# The `client` fixture covers 2026-09 and 2026-10 with 2 stations each; 2026-10 misses 3 hours.


def test_datenstand_carries_coverage_gaps_and_timetable_changes(client: TestClient):
    body = client.get("/datenstand").json()
    body.pop("fehlende_stunden_tage")  # the pipeline's mini source: see the next test
    assert body == {
        "monate": ["2026-09", "2026-10"],
        "bahnhoefe": 2,
        "vollabdeckung_ab": "2026-09",
        "fehlende_stunden": {"2026-10": 3},
        "fahrplanwechsel": [],
        "erster_tag": "2026-09-01",
        "letzter_tag": "2026-10-31",
        "heute": None,  # the fixture has no live data
        "heute_stand": None,
        "heute_stand_rest": None,
        "live_tage": [],  # nor collector days
        "plan_erster_tag": None,  # nor planner files
        "plan_letzter_tag": None,
    }


def test_datenstand_carries_the_day_range_and_only_the_days_with_gaps(
    client: TestClient, tmp_path, monkeypatch
):
    write_tage(tmp_path / "tage.parquet", monkeypatch, [("2026-09-29", 0), ("2026-09-30", 5)])
    body = client.get("/datenstand").json()
    assert (body["erster_tag"], body["letzter_tag"]) == ("2026-09-29", "2026-09-30")
    assert body["fehlende_stunden_tage"] == {"2026-09-30": 5}


def test_timetable_change_inside_the_data_range(client: TestClient, tmp_path, monkeypatch):
    rows = [("2026-11", 0, 2), ("2026-12", 0, 2)]
    write_monate(tmp_path / "range.parquet", monkeypatch, rows)
    assert client.get("/datenstand").json()["fahrplanwechsel"] == ["2026-12-13"]


def sparse_start(tmp_path, monkeypatch) -> None:
    """September has under half the stations of October, so full coverage starts in October."""
    write_monate(tmp_path / "sparse.parquet", monkeypatch, [("2026-09", 0, 1), ("2026-10", 0, 3)])


def test_default_period_starts_at_full_coverage(client: TestClient, tmp_path, monkeypatch):
    sparse_start(tmp_path, monkeypatch)
    assert client.get("/datenstand").json()["vollabdeckung_ab"] == "2026-10"
    default = client.get("/heatmap").json()
    assert (default["n"], default["von"]) == (1, "2026-10")
    explicit = client.get("/heatmap", params={"von": "2026-09"}).json()
    assert (explicit["n"], explicit["von"]) == (6, "2026-09")


def test_default_period_is_not_applied_when_bis_ends_before_full_coverage(
    client: TestClient, tmp_path, monkeypatch
):
    sparse_start(tmp_path, monkeypatch)
    before = client.get("/heatmap", params={"bis": "2026-09"}).json()
    assert (before["n"], before["von"], before["bis"]) == (5, "2026-09", "2026-09")
    inside = client.get("/heatmap", params={"bis": "2026-10"}).json()
    assert (inside["n"], inside["von"]) == (1, "2026-10")


def test_default_period_applies_to_station_statistics(client: TestClient, tmp_path, monkeypatch):
    sparse_start(tmp_path, monkeypatch)
    assert client.get("/stationen/1/statistik").json()["n"] == 0
    assert client.get("/stationen/1/statistik", params={"von": "2026-09"}).json()["n"] == 5


def test_default_period_applies_to_the_map(client: TestClient, tmp_path, monkeypatch):
    sparse_start(tmp_path, monkeypatch)
    # the map reads the day table, where the mini data has every stop on 2026-09-07
    assert client.get("/karte").json()["n"] == 0
    assert client.get("/karte", params={"von": "2026-09"}).json()["n"] == 6


def write_plan(path, days: list[list[date]]) -> None:
    pl.DataFrame({"fahrt": list(range(len(days))), "tage": days}).write_parquet(path)


def test_datenstand_carries_the_first_and_last_day_of_the_plan(client: TestClient):
    write_plan(
        main.PLAN_FAHRTEN_PATH,
        [[date(2026, 11, 20), date(2026, 11, 14)], [date(2026, 12, 3)], [date(2026, 11, 16)]],
    )
    body = client.get("/datenstand").json()
    assert (body["plan_erster_tag"], body["plan_letzter_tag"]) == ("2026-11-14", "2026-12-03")


def test_the_plan_days_follow_a_replaced_plan_file(client: TestClient):
    write_plan(main.PLAN_FAHRTEN_PATH, [[date(2026, 11, 14), date(2026, 11, 20)]])
    first = client.get("/datenstand").json()
    assert (first["plan_erster_tag"], first["plan_letzter_tag"]) == ("2026-11-14", "2026-11-20")
    # the daily job replaces the file: a new modified time is the cache key
    write_plan(main.PLAN_FAHRTEN_PATH, [[date(2026, 11, 15), date(2026, 11, 21)]])
    stamp = os.stat(main.PLAN_FAHRTEN_PATH).st_mtime_ns + 1_000_000_000
    os.utime(main.PLAN_FAHRTEN_PATH, ns=(stamp, stamp))
    second = client.get("/datenstand").json()
    assert (second["plan_erster_tag"], second["plan_letzter_tag"]) == ("2026-11-15", "2026-11-21")
    os.remove(main.PLAN_FAHRTEN_PATH)  # and one that vanished from the blob
    gone = client.get("/datenstand").json()
    assert (gone["plan_erster_tag"], gone["plan_letzter_tag"]) == (None, None)


@pytest.mark.parametrize("damage", ["garbage", "no tage column"])
def test_an_unreadable_plan_file_leaves_the_plan_days_empty_and_the_rest_intact(
    client: TestClient, caplog: pytest.LogCaptureFixture, damage: str
):
    if damage == "garbage":
        open(main.PLAN_FAHRTEN_PATH, "wb").write(b"not a parquet file")
    else:
        pl.DataFrame({"fahrt": [1]}).write_parquet(main.PLAN_FAHRTEN_PATH)
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        r = client.get("/datenstand")
    assert r.status_code == 200
    assert (r.json()["plan_erster_tag"], r.json()["plan_letzter_tag"]) == (None, None)
    assert r.json()["letzter_tag"] == "2026-10-31"
    lines = [m.getMessage() for m in caplog.records if "plan dates unreadable" in m.getMessage()]
    assert len(lines) == 1
