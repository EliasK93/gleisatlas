from datetime import date, timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient

from backend import main
from core.connections import Connection, Leg
from core.replay import ReplayStats

# Mini timetable for Monday 2026-11-16 (the plan covers the 16th and 17th). A "1000" and C "3000"
# are single stops; B is a station group of the EVAs "2000" and "2001". Trains (fahrt, minutes of
# the day):
#   0 RE 1  A 08:00 -> B 08:40      1 RE 2  B2 08:50 -> C 10:00    (regional)
#   2 IC 1  A 08:30 -> B 09:10      3 IC 2  B2 09:20 -> C 10:30    (fern)
#   4 ICE 9 A 09:40 -> C 11:00      (fern, departs after a 08:00 + 90 minutes window)
#   5 RE 7  A 12:00 -> C 13:00      (regional; its history was recorded at A2, a sibling EVA of A)
# From 08:00 on, A -> C has two connections: RE 1 + RE 2 (arrives 10:00) and IC 1 + IC 2 (10:30).

DATUM = "2026-11-16"
A, A2, B, B2, C, D = "1000", "1001", "2000", "2001", "3000", "4000"
MONDAYS = [date(2026, 11, 9) - timedelta(weeks=i) for i in range(15)]  # the sample: 15 days

# (fahrt, linie, kategorie, EVAs, arrivals, departures)
PLAN_TRIPS = [
    (0, "RE 1", "regional", [A, B], [None, 520], [480, None]),
    (1, "RE 2", "regional", [B2, C], [None, 600], [530, None]),
    (2, "IC 1", "fern", [A, B], [None, 550], [510, None]),
    (3, "IC 2", "fern", [B2, C], [None, 630], [560, None]),
    (4, "ICE 9", "fern", [A, C], [None, 660], [580, None]),
    (5, "RE 7", "regional", [A, C], [None, 780], [720, None]),
]
ROW_COLUMNS = {
    "linie": pl.String,
    "day": pl.Date,
    "trip": pl.String,
    "zug": pl.String,
    "num": pl.Int32,
    "eva": pl.String,
    "an_plan": pl.Int16,
    "an_delay": pl.Int16,
    "ab_plan": pl.Int16,
    "ab_delay": pl.Int16,
    "arrival_is_canceled": pl.Boolean,
    "departure_is_canceled": pl.Boolean,
}


def ride(day, trip, linie, board, alight, ab, an, *, cancelled=False):
    """A train's board and alight stop on one day; ab and an are (planned minute, delay)."""
    return [
        (linie, day, trip, trip, 1, board, None, None, ab[0], ab[1], False, cancelled),
        (linie, day, trip, trip, 2, alight, an[0], an[1], None, None, False, False),
    ]


def history() -> list[tuple]:
    """15 Mondays. RE 1 -> RE 2 (change B -> B2, 5 minutes of slack): on 12 days all on time; on 2
    days RE 1 is 3 late (change made, 8 minutes would have sufficed) and RE 2 arrives 3 late
    (10:03); on 1 day RE 1 is 10 late and misses RE 2, and an RE 2 at 09:00 (10:10) takes over.
    IC 1 -> IC 2: always on time, but IC 2 is cancelled at its departure on the first day."""
    rows: list[tuple] = []
    for i, day in enumerate(MONDAYS):
        feeder = 3 if i in (12, 13) else 10 if i == 14 else 0
        late = 3 if i in (12, 13) else 0
        rows += ride(day, f"re1-{i}", "RE1:A", A, B, (480, 0), (520, feeder))
        rows += ride(day, f"re2-{i}", "RE2:B2", B2, C, (530, 0), (600, late))
        rows += ride(day, f"ic1-{i}", "IC1:A", A, B, (510, 0), (550, 0))
        rows += ride(day, f"ic2-{i}", "IC2:B2", B2, C, (560, 0), (630, 0), cancelled=i == 0)
    for i, day in enumerate(MONDAYS):  # RE 7 recorded at A2, 4 minutes late on the first 3 days
        rows += ride(day, f"re7-{i}", "RE7:A2", A2, C, (720, 0), (780, 4 if i < 3 else 0))
    rows += ride(MONDAYS[14], "re2-late", "RE2:B2", B2, C, (540, 0), (610, 0))
    # station D: arrivals with delay None (on time), 2, 4, 10, 20 and six on time, plus a cancelled
    # arrival and a departure-only stop, which both do not count
    delays = [None, 0, 0, 0, 0, 0, 0, 2, 4, 10, 20]
    for i, delay in enumerate(delays):
        rows.append(
            ("RE9:D", MONDAYS[0], f"d{i}", f"d{i}", 1, D, 300, delay, None, None, False, False)
        )
    rows.append(("RE9:D", MONDAYS[0], "dx", "dx", 1, D, 300, None, None, None, True, False))
    rows.append(("RE9:D", MONDAYS[0], "dy", "dy", 1, D, None, None, 300, 7, False, False))
    return rows


@pytest.fixture
def planner(tmp_path, monkeypatch) -> TestClient:
    stations = pl.DataFrame(
        {
            "eva": [A, B, B2, C],
            "name": ["Alpha", "Beta", "Beta Nord", "Gamma"],
            "n": [1, 1, 1, 1],
            "lat": [50.0, 50.1, 50.1, 50.2],
            "lon": [7.0, 7.1, 7.1, 7.2],
            "land": ["Nordrhein-Westfalen"] * 4,
        }
    )
    stations.write_parquet(tmp_path / "stations.parquet")
    fahrten = pl.DataFrame(
        {
            "fahrt": [t[0] for t in PLAN_TRIPS],
            "linie": [t[1] for t in PLAN_TRIPS],
            "kategorie": [t[2] for t in PLAN_TRIPS],
            "tage": [[date(2026, 11, 16), date(2026, 11, 17)]] * len(PLAN_TRIPS),
        },
        schema_overrides={"fahrt": pl.Int32},
    )
    halte = pl.DataFrame(
        [
            (t[0], eva, eva if eva != B2 else B, an, ab)
            for t in PLAN_TRIPS
            for eva, an, ab in zip(t[3], t[4], t[5], strict=True)
        ],
        schema={
            "fahrt": pl.Int32,
            "eva": pl.String,
            "gruppe": pl.String,
            "an": pl.Int16,
            "ab": pl.Int16,
        },
        orient="row",
    )
    rows = pl.DataFrame(history(), schema=ROW_COLUMNS, orient="row").sort("eva")
    pl.DataFrame(  # A and A2 are one station, B and B2 too
        {"eva": [A, A2, B, B2, C, D], "gruppe": [A, A, B, B, C, D]}
    ).write_parquet(tmp_path / "gruppen.parquet")
    fahrten.write_parquet(tmp_path / "plan_fahrten.parquet")
    halte.write_parquet(tmp_path / "plan_halte.parquet")
    rows.write_parquet(tmp_path / "replay.parquet")
    monkeypatch.setattr(main, "STATIONS_PATH", str(tmp_path / "stations.parquet"))
    monkeypatch.setattr(main, "PLAN_FAHRTEN_PATH", str(tmp_path / "plan_fahrten.parquet"))
    monkeypatch.setattr(main, "PLAN_HALTE_PATH", str(tmp_path / "plan_halte.parquet"))
    monkeypatch.setattr(main, "REPLAY_PATH", str(tmp_path / "replay.parquet"))
    monkeypatch.setattr(main, "GRUPPEN_PATH", str(tmp_path / "gruppen.parquet"))
    return TestClient(main.app)


def verbindungen(client: TestClient, **params) -> dict:
    query = {"von": A, "nach": C, "datum": DATUM, "zeit": "08:00", "fenster": 90, **params}
    r = client.get("/verbindungen", params=query)
    assert r.status_code == 200, r.text
    return r.json()


def test_every_connection_of_a_relation_with_a_change_in_90_minutes_has_its_risks(
    planner: TestClient,
):
    body = verbindungen(planner, frist="10:01")
    assert (body["datum"], body["stichprobe_von"], body["stichprobe_bis"]) == (
        DATUM,
        "2026-08-03",
        "2026-11-09",
    )
    first, second = body["verbindungen"]  # the ICE 9 leaves after the window and is not listed

    assert (first["ab"], first["an"], first["umstiege"]) == (480, 600, 1)
    assert [
        (t["linie"], t["von_name"], t["ab"], t["nach_name"], t["an"]) for t in first["teilstrecken"]
    ] == [("RE 1", "Alpha", 480, "Beta", 520), ("RE 2", "Beta Nord", 530, "Gamma", 600)]
    assert (first["n"], first["wenig_daten"], first["unabhaengig"]) == (15, False, False)
    # arrivals 10:00 (12 days), 10:03 (2), 10:10 (1, after the missed change)
    assert (first["median"], first["p90"]) == (600.0, 603.0)
    assert first["ausfallrisiko"] == 0.0
    assert first["puenktlich"] == pytest.approx(14 / 15)
    assert first["frist_anteil"] == pytest.approx(12 / 15)  # by 10:01
    # one of 15 changes missed; the change that would have sufficed: 5 (12 days), 8 (2), 15 (1)
    assert first["wechsel"] == [
        {"risiko": pytest.approx(1 / 15), "p80": 5.0, "p90": 8.0, "p95": 15.0}
    ]

    assert (second["ab"], second["an"], second["umstiege"]) == (510, 630, 1)
    assert [t["linie"] for t in second["teilstrecken"]] == ["IC 1", "IC 2"]
    assert second["n"] == 15  # the cancelled day is counted
    assert (second["median"], second["p90"]) == (630.0, 630.0)
    assert second["ausfallrisiko"] == pytest.approx(1 / 15)
    assert second["puenktlich"] == pytest.approx(14 / 15)
    assert second["frist_anteil"] == 0.0
    # the cancelled day never reached the change: 14 changes, none missed, 5 minutes enough
    assert second["wechsel"] == [{"risiko": 0.0, "p80": 5.0, "p90": 5.0, "p95": 5.0}]


def test_the_arrivals_of_a_connection_are_its_distribution_and_agree_with_the_median(
    planner: TestClient,
):
    first, second = verbindungen(planner)["verbindungen"]
    # 10:00 (12 days), 10:03 (2), 10:10 (1)
    assert [(a["an"], a["anteil"]) for a in first["ankuenfte"]] == [
        (600, pytest.approx(12 / 15)),
        (603, pytest.approx(2 / 15)),
        (610, pytest.approx(1 / 15)),
    ]
    assert sum(a["anteil"] for a in first["ankuenfte"]) == pytest.approx(1.0)
    assert first["ankuenfte"][0]["an"] == first["median"]
    # the cancelled day is no arrival
    assert [(a["an"], a["anteil"]) for a in second["ankuenfte"]] == [(630, pytest.approx(14 / 15))]
    assert sum(a["anteil"] for a in second["ankuenfte"]) == pytest.approx(
        1 - second["ausfallrisiko"]
    )


def test_the_day_type_of_the_date_counts_a_nationwide_holiday_as_a_sunday(planner: TestClient):
    holiday = "2026-12-25"  # a Friday
    plan = pl.read_parquet(main.PLAN_FAHRTEN_PATH)
    plan.with_columns(tage=pl.lit([date(2026, 11, 16), date(2026, 12, 25)])).write_parquet(
        main.PLAN_FAHRTEN_PATH
    )
    assert verbindungen(planner)["tagestyp"] == "werktag"
    body = verbindungen(planner, datum=holiday)
    assert body["tagestyp"] == "sonntag"
    assert [c["ankuenfte"] for c in body["verbindungen"]] == [[], []]  # no earlier Sunday


def test_without_a_deadline_the_share_is_empty_and_a_smaller_slack_changes_the_change_times(
    planner: TestClient,
):
    [first, _] = verbindungen(planner, umstieg_min=0)["verbindungen"]
    assert first["frist_anteil"] is None
    assert first["wechsel"][0]["p95"] == 10.0  # 10 - 0 + 0 on the late day


def test_a_station_stands_for_its_group_and_the_arrival_window_works_on_arrivals(
    planner: TestClient,
):
    # no train alights at 2001, but it shares the group of 2000
    body = verbindungen(planner, nach=B2)
    assert [(c["ab"], c["an"], c["umstiege"]) for c in body["verbindungen"]] == [
        (480, 520, 0),
        (510, 550, 0),
    ]
    assert {t["nach_eva"] for c in body["verbindungen"] for t in c["teilstrecken"]} == {B}
    assert verbindungen(planner, nach=B) == body

    by_arrival = verbindungen(planner, bezug="an", zeit="09:50", fenster=60)
    assert [c["an"] for c in by_arrival["verbindungen"]] == [600, 630]  # not the ICE 9 at 11:00


def test_a_train_recorded_at_a_sibling_eva_of_its_boarding_station_still_has_its_history(
    planner: TestClient,
):
    # RE 7 boards at A (1000); the 15 past days were recorded at A2 (1001), arriving 4 late on 3
    [re7] = verbindungen(planner, zeit="11:30")["verbindungen"]
    assert [t["von_eva"] for t in re7["teilstrecken"]] == [A]
    assert (re7["n"], re7["wenig_daten"]) == (15, False)
    assert (re7["median"], re7["p90"], re7["puenktlich"]) == (780.0, 784.0, 1.0)


def test_the_categories_filter_reaches_the_search(planner: TestClient):
    def trains(**params) -> list[list[str]]:
        found = verbindungen(planner, **params)["verbindungen"]
        return [[t["linie"] for t in c["teilstrecken"]] for c in found]

    assert trains(kategorien=["regional"]) == [["RE 1", "RE 2"]]
    assert trains(kategorien=["fern"]) == [["IC 1", "IC 2"]]
    assert len(trains(kategorien=["fern", "regional"])) == 2


def test_the_limit_of_changes_reaches_the_search(planner: TestClient):
    assert verbindungen(planner, max_umstiege=0)["verbindungen"] == []
    assert (
        verbindungen(planner, max_umstiege=0, fenster=240, zeit="09:30")["verbindungen"][0][
            "teilstrecken"
        ][0]["linie"]
        == "ICE 9"
    )


def test_a_relation_without_a_connection_is_an_empty_list(planner: TestClient):
    assert verbindungen(planner, von=C, nach=A) == {
        "datum": DATUM,
        "stichprobe_von": None,
        "stichprobe_bis": None,
        "tagestyp": "werktag",
        "verbindungen": [],
    }


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"von": "9999"}, 404),
        ({"nach": "9999"}, 404),
        ({"nach": A}, 422),  # the same station
        ({"nach": B2, "von": B}, 422),  # the same group
        ({"datum": "2026-11-15"}, 422),  # before the plan
        ({"datum": "2026-11-18"}, 422),  # after the plan
        ({"datum": "2026-02-30"}, 422),
        ({"zeit": "25:00"}, 422),
        ({"zeit": "8:00"}, 422),
        ({"frist": "10:60"}, 422),
        ({"fenster": 14}, 422),
        ({"fenster": 241}, 422),
        ({"bezug": "um"}, 422),
        ({"kategorien": ["bus"]}, 422),
        ({"max_umstiege": 4}, 422),
        ({"umstieg_min": 31}, 422),
        ({"von": "a1"}, 422),
    ],
)
def test_a_bad_request_is_answered_with_404_or_422(planner: TestClient, params, status):
    query = {"von": A, "nach": C, "datum": DATUM, "zeit": "08:00", **params}
    assert planner.get("/verbindungen", params=query).status_code == status


@pytest.mark.parametrize(
    "name", ["PLAN_FAHRTEN_PATH", "PLAN_HALTE_PATH", "REPLAY_PATH", "GRUPPEN_PATH"]
)
def test_a_missing_planner_file_gives_503_on_both_routes(
    planner: TestClient, monkeypatch, tmp_path, name
):
    monkeypatch.setattr(main, name, str(tmp_path / "missing.parquet"))
    query = {"von": A, "nach": C, "datum": DATUM, "zeit": "08:00"}
    assert planner.get("/verbindungen", params=query).status_code == 503
    if name in ("REPLAY_PATH", "GRUPPEN_PATH"):
        assert planner.get("/umstiegszeit", params={"bhf": D}).status_code == 503


def test_the_change_time_at_a_station_covers_80_90_and_95_percent_of_the_arrivals(
    planner: TestClient,
):
    # eleven arrivals count (on time x7, 2, 4, 10, 20 late), plus the slack of 5 minutes: 5 (x7),
    # 7, 9, 15, 25; the cancelled arrival and the departure-only stop are left out
    r = planner.get("/umstiegszeit", params={"bhf": D})
    assert r.status_code == 200
    assert r.json() == {
        "bhf": D,
        "umstieg_min": 5,
        "linie": None,
        "kategorie": None,
        "n": 11,
        "p80": 9.0,
        "p90": 15.0,
        "p95": 25.0,
    }
    r = planner.get("/umstiegszeit", params={"bhf": D, "umstieg_min": 10})
    assert r.json() == {
        "bhf": D,
        "umstieg_min": 10,
        "linie": None,
        "kategorie": None,
        "n": 11,
        "p80": 14.0,
        "p90": 20.0,
        "p95": 30.0,
    }


@pytest.mark.parametrize(
    ("params", "n"),
    [
        ({}, 46),  # RE 2 (16 arrivals), IC 2 (15) and RE 7 (15) arrive at C
        ({"linie": "RE2:B2"}, 16),
        ({"linie": "IC2:B2"}, 15),
        ({"kategorie": "fern"}, 15),
        ({"kategorie": "regional"}, 31),
        ({"linie": "IC2:B2", "kategorie": "fern"}, 15),
    ],
)
def test_the_change_time_can_be_narrowed_to_a_line_or_a_category(planner: TestClient, params, n):
    r = planner.get("/umstiegszeit", params={"bhf": C, **params})
    assert r.status_code == 200
    body = r.json()
    assert body["n"] == n
    assert (body["linie"], body["kategorie"]) == (params.get("linie"), params.get("kategorie"))


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({"linie": "XX9:Z"}, 404),  # an unknown line
        ({"linie": "IC2:B2", "kategorie": "regional"}, 404),  # no arrival left
        ({"kategorie": "bus"}, 422),
        ({"linie": ""}, 422),
        ({"linie": "x" * 200}, 404),  # the longest id the line page takes
        ({"linie": "x" * 201}, 422),
        ({"linie": "RE2\n:B2"}, 422),  # a control character
    ],
)
def test_a_bad_or_empty_narrowing_of_the_change_time_is_answered_with_404_or_422(
    planner: TestClient, params, status
):
    assert planner.get("/umstiegszeit", params={"bhf": C, **params}).status_code == status


@pytest.mark.parametrize(
    ("params", "status"),
    [({"bhf": "9999"}, 404), ({"bhf": "x"}, 422), ({"bhf": D, "umstieg_min": 31}, 422), ({}, 422)],
)
def test_a_station_without_arrivals_or_a_bad_request_is_answered_with_404_or_422(
    planner: TestClient, params, status
):
    assert planner.get("/umstiegszeit", params=params).status_code == status


def test_a_train_the_feed_cut_in_two_is_one_row_without_a_change(planner: TestClient):
    # RE 11 A 13:00 -> B 13:30 continues as a second trip B 13:31 -> C 14:00 (`weiter` on the
    # first); the past has the two pieces as separate trains
    plan = pl.read_parquet(main.PLAN_FAHRTEN_PATH)
    halte = pl.read_parquet(main.PLAN_HALTE_PATH)
    pieces = [(6, [A, B], [None, 810], [780, None]), (7, [B, C], [None, 840], [811, None])]
    new_plan = pl.DataFrame(
        {
            "fahrt": [6, 7],
            "linie": ["RE 11"] * 2,
            "kategorie": ["regional"] * 2,
            "tage": [[date(2026, 11, 16), date(2026, 11, 17)]] * 2,
            "weiter": [7, None],
        },
        schema_overrides={"fahrt": pl.Int32, "weiter": pl.Int32},
    )
    new_halte = pl.DataFrame(
        [
            (f, e, e, an, ab)
            for f, evas, ans, abs_ in pieces
            for e, an, ab in zip(evas, ans, abs_, strict=True)
        ],
        schema=halte.schema,
        orient="row",
    )
    pl.concat([plan.with_columns(weiter=pl.lit(None, pl.Int32)), new_plan]).write_parquet(
        main.PLAN_FAHRTEN_PATH
    )
    pl.concat([halte, new_halte]).write_parquet(main.PLAN_HALTE_PATH)
    rows = [
        r
        for day in MONDAYS
        for r in ride(day, f"re11a-{day}", "RE11:A", A, B, (780, 0), (810, 0))
        + ride(day, f"re11b-{day}", "RE11:B", B, C, (811, 0), (840, 0))
    ]
    pl.concat(
        [
            pl.read_parquet(main.REPLAY_PATH),
            pl.DataFrame(rows, schema=ROW_COLUMNS, orient="row"),
        ]
    ).sort("eva").write_parquet(main.REPLAY_PATH)

    [row] = verbindungen(planner, zeit="12:30", fenster=60)["verbindungen"]
    assert (row["ab"], row["an"], row["umstiege"]) == (780, 840, 0)
    assert [(t["linie"], t["durch"]) for t in row["teilstrecken"]] == [
        ("RE 11", False),
        ("RE 11", True),
    ]
    assert row["wechsel"] == []
    assert row["n"] > 0


TWIN_TRIPS = [(0, "IC 55"), (1, "ICE 43")]  # both A 09:11 -> C 10:21 in the feed


@pytest.fixture
def twin_planner(tmp_path, monkeypatch):
    """A feed that lists IC 55 and ICE 43 as two trains over the same stops and minutes; the
    returned function writes the past (replay rows) and gives the client."""

    def build(history_rows: list[tuple]) -> TestClient:
        pl.DataFrame({"eva": [A, C], "name": ["Alpha", "Gamma"]}).write_parquet(
            tmp_path / "stations.parquet"
        )
        pl.DataFrame(
            {
                "fahrt": [t[0] for t in TWIN_TRIPS],
                "linie": [t[1] for t in TWIN_TRIPS],
                "kategorie": ["fern"] * 2,
                "tage": [[date(2026, 11, 16)]] * 2,
            },
            schema_overrides={"fahrt": pl.Int32},
        ).write_parquet(tmp_path / "plan_fahrten.parquet")
        pl.DataFrame(
            [
                (t[0], eva, eva, an, ab)
                for t in TWIN_TRIPS
                for eva, an, ab in ((A, None, 551), (C, 621, None))
            ],
            schema={
                "fahrt": pl.Int32,
                "eva": pl.String,
                "gruppe": pl.String,
                "an": pl.Int16,
                "ab": pl.Int16,
            },
            orient="row",
        ).write_parquet(tmp_path / "plan_halte.parquet")
        pl.DataFrame({"eva": [A, C, D], "gruppe": [A, C, D]}).write_parquet(
            tmp_path / "gruppen.parquet"
        )
        rows = history_rows or ride(MONDAYS[0], "x", "RE9:D", D, D, (300, 0), (310, 0))
        pl.DataFrame(rows, schema=ROW_COLUMNS, orient="row").sort("eva").write_parquet(
            tmp_path / "replay.parquet"
        )
        for name, file in (
            ("STATIONS_PATH", "stations"),
            ("PLAN_FAHRTEN_PATH", "plan_fahrten"),
            ("PLAN_HALTE_PATH", "plan_halte"),
            ("REPLAY_PATH", "replay"),
            ("GRUPPEN_PATH", "gruppen"),
        ):
            monkeypatch.setattr(main, name, str(tmp_path / f"{file}.parquet"))
        return TestClient(main.app)

    return build


def twin_history(*, with_ic: bool) -> list[tuple]:
    """15 Mondays at A 09:11 -> C 10:21: ICE 204 always 5 late, IC 2441 (when it ran) on time."""
    rows: list[tuple] = []
    for i, day in enumerate(MONDAYS):
        rows += ride(day, f"ice-{i}", "ICE 204:X", A, C, (551, 0), (621, 5))
        if with_ic:
            rows += ride(day, f"ic-{i}", "IC 2441:Y", A, C, (551, 0), (621, 0))
    return rows


def test_two_feed_trains_that_are_two_trains_in_the_data_are_two_rows_with_their_own_history(
    twin_planner,
):
    client = twin_planner(twin_history(with_ic=True))
    ic, ice = verbindungen(client, zeit="09:00")["verbindungen"]
    assert [t["linie"] for c in (ic, ice) for t in c["teilstrecken"]] == ["IC 55", "ICE 43"]
    assert (ic["n"], ic["median"]) == (15, 621.0)
    assert (ice["n"], ice["median"]) == (15, 626.0)


def test_two_feed_trains_that_are_one_train_in_the_data_are_one_row_with_both_lines(twin_planner):
    client = twin_planner(twin_history(with_ic=False))
    body = verbindungen(client, zeit="09:00")
    [row] = body["verbindungen"]
    assert [t["linie"] for t in row["teilstrecken"]] == ["IC 55 / ICE 43"]
    assert (row["ab"], row["an"], row["n"], row["median"]) == (551, 621, 15, 626.0)


def test_rows_without_history_are_never_merged(twin_planner):
    client = twin_planner([])  # nothing recorded at A or C
    rows = verbindungen(client, zeit="09:00")["verbindungen"]
    assert [(t["linie"], c["n"]) for c in rows for t in c["teilstrecken"]] == [
        ("IC 55", 0),
        ("ICE 43", 0),
    ]


def test_trains_that_merge_keep_their_order_and_name_every_train_once(twin_planner):
    # a third feed train with the first one's name merges too, but its name is listed once
    client = twin_planner(twin_history(with_ic=False))
    plan = pl.read_parquet(main.PLAN_FAHRTEN_PATH)
    halte = pl.read_parquet(main.PLAN_HALTE_PATH)
    extra = plan.head(1).with_columns(fahrt=pl.lit(2, pl.Int32), linie=pl.lit("ICE 43"))
    more = halte.filter(pl.col("fahrt") == 0).with_columns(fahrt=pl.lit(2, pl.Int32))
    pl.concat([plan, extra]).write_parquet(main.PLAN_FAHRTEN_PATH)
    pl.concat([halte, more]).write_parquet(main.PLAN_HALTE_PATH)
    [row] = verbindungen(client, zeit="09:00")["verbindungen"]
    assert [t["linie"] for t in row["teilstrecken"]] == ["IC 55 / ICE 43"]


def test_connections_over_the_same_trips_but_other_transfer_minutes_are_not_merged():
    def stats(trips) -> ReplayStats:
        return ReplayStats(15, False, False, None, None, 600.0, 603.0, 0.0, 1.0, None, (), trips)

    def connection(an: int) -> Connection:
        return Connection(legs=(Leg(0, "IC 55", A, 551, C, an),))

    same = ((MONDAYS[0], "x"),)
    rows = main.same_trains(
        [connection(621), connection(621), connection(625)], [stats((same,))] * 3
    )
    assert [len(r[2][0]) for r in rows] == [2, 1]
