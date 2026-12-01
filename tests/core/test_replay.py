from dataclasses import replace
from datetime import date, timedelta

import polars as pl
import pytest

from core.connections import Connection, Leg
from core.replay import (
    ReplayStats,
    StationTransfer,
    TransferStats,
    day_type,
    match_legs,
    replay,
    sample_days,
    umstiegszeit,
)

SCHEMA = {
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

Row = tuple[
    str, date, str, str, int, str, int | None, int | None, int | None, int | None, bool, bool
]
# (planned minute, delay or None, cancelled)
Time = tuple[int, int | None] | tuple[int, int | None, bool]


def ride(
    day: date, trip: str, linie: str, board: str, alight: str, ab: Time, an: Time
) -> list[Row]:
    """A trip's board and alight stop on one day."""
    ab_x = len(ab) == 3 and ab[2]
    an_x = len(an) == 3 and an[2]
    return [
        (linie, day, trip, trip, 1, board, None, None, ab[0], ab[1], False, ab_x),
        (linie, day, trip, trip, 2, alight, an[0], an[1], None, None, an_x, False),
    ]


def frame(rows: list[Row]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=SCHEMA, orient="row").sort("eva")


GROUPS = {"eva": pl.String, "gruppe": pl.String}
NO_GROUPS = pl.DataFrame(schema=GROUPS)  # every EVA is its own group
SIBLINGS = pl.DataFrame({"eva": ["B", "B2", "BS"], "gruppe": ["B", "B", "B"]}, schema=GROUPS)

MON, TUE, WED, THU, FRI = (date(2026, 11, 9) + timedelta(days=i) for i in range(5))
SAT = date(2026, 11, 7)

# RE 1 from A at 08:00 to B at 08:40, then RE 2 from B2 (B's group) at 08:50 to C at 10:00:
# 10 minutes planned for the change, 5 of them needed as slack
RE1 = Leg(fahrt=1, linie="RE 1", ab_eva="A", ab=480, an_eva="B", an=520)
RE2 = Leg(fahrt=2, linie="RE 2", ab_eva="B2", ab=530, an_eva="C", an=600)
CHANGE = Connection(legs=(RE1, RE2))

FOUR_DAYS = frame(
    [
        # Monday: RE 1 is 12 late (08:52), RE 2 leaves on time at 08:50, so the change is missed.
        # The next RE 2 that is not cancelled leaves at 09:20 and arrives at 10:30 + 3 = 10:33;
        # the cancelled RE 2 at 09:05 and the RB 9 at 09:00 do not count.
        *ride(MON, "a1", "RE1:A", "A", "B", (480, 0), (520, 12)),
        *ride(MON, "b1", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
        *ride(MON, "b1x", "RE2:B2", "B2", "C", (560, 0), (630, 3)),
        *ride(MON, "b1y", "RE2:B2", "B2", "C", (545, 0, True), (615, 0)),
        *ride(MON, "r1", "RB9:B2", "B2", "C", (540, 0), (610, 0)),
        # Tuesday: RE 1 is 20 late (09:00), RE 2 leaves 2 late (08:52): missed. The 09:20 RE 2 is
        # cancelled at C and the 11:00 one is more than 120 minutes after 08:50: the day fails.
        *ride(TUE, "a2", "RE1:A", "A", "B", (480, 0), (520, 20)),
        *ride(TUE, "b2", "RE2:B2", "B2", "C", (530, 2), (600, 2)),
        *ride(TUE, "b2x", "RE2:B2", "B2", "C", (560, 0), (630, 0, True)),
        *ride(TUE, "b2z", "RE2:B2", "B2", "C", (660, 0), (730, 0)),
        # Wednesday: RE 2 is cancelled; the delays without a value count as on time
        *ride(WED, "a3", "RE1:A", "A", "B", (480, None), (520, None)),
        *ride(WED, "b3", "RE2:B2", "B2", "C", (530, None, True), (600, None, True)),
        # Thursday: RE 2 runs at 08:52, not at 08:50: it did not run that day
        *ride(THU, "a4", "RE1:A", "A", "B", (480, 0), (520, 0)),
        *ride(THU, "b4", "RE2:B2", "B2", "C", (532, 0), (602, 0)),
        # a Saturday and the chosen date itself are not in the sample
        *ride(SAT, "a5", "RE1:A", "A", "B", (480, 0), (520, 0)),
        *ride(SAT, "b5", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
        *ride(FRI, "a6", "RE1:A", "A", "B", (480, 0), (520, 0)),
        *ride(FRI, "b6", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
    ]
)


def test_four_days_give_a_saved_change_a_failed_change_a_cancellation_and_a_day_not_counted():
    [stats] = replay([CHANGE], FOUR_DAYS, FRI, NO_GROUPS, frist=632, min_n=3)
    assert stats == ReplayStats(
        n=3,  # Thursday is not counted
        wenig_daten=False,
        unabhaengig=False,
        first_day=MON,
        last_day=WED,
        # 10:33 (Monday), then the failed Tuesday and the cancelled Wednesday
        median=None,
        p90=None,
        cancellation_risk=1 / 3,
        punctual_share=0.0,  # 33 minutes late on Monday
        # 10:33 is just after the 10:32 deadline; the RB 9 (10:10) or the cancelled RE 2 (10:15)
        # would be before it
        deadline_share=0.0,
        # missed on Monday and Tuesday, Wednesday never reached the change; the change that
        # would have sufficed: 12 - 0 + 5 = 17 and 20 - 2 + 5 = 23 minutes
        transfers=(TransferStats(risk=1.0, p80=23.0, p90=23.0, p95=23.0),),
    )


def test_below_the_threshold_the_legs_are_combined_as_if_independent():
    # RE 1 ran on 4 days (arrivals 08:52, 09:00, 08:40, 08:40), RE 2 on 3 (08:50 to 10:00,
    # 08:52 to 10:02, cancelled): 12 combinations. Cancelled 4; the late RE 1 misses both RE 2
    # (4, failed without a fallback); the punctual one twice reaches each (10:00 and 10:02).
    [stats] = replay([CHANGE], FOUR_DAYS, FRI, NO_GROUPS, frist=640)
    assert stats == ReplayStats(
        n=3,
        wenig_daten=True,
        unabhaengig=True,
        first_day=MON,
        last_day=THU,
        median=None,  # 4 arrivals of 12
        p90=None,
        cancellation_risk=4 / 12,
        punctual_share=4 / 12,
        deadline_share=4 / 12,
        # needed (count): 3 (2), 5 (2), 15, 17, 23, 25; missed 4 of 8
        transfers=(TransferStats(risk=0.5, p80=23.0, p90=25.0, p95=25.0),),
    )


def test_a_connection_without_a_change_is_never_combined_as_independent():
    [stats] = replay([Connection(legs=(RE1,))], FOUR_DAYS, FRI, NO_GROUPS)
    # arrivals 08:40, 08:40, 08:52, 09:00
    assert (stats.n, stats.wenig_daten, stats.unabhaengig) == (4, True, False)
    assert (stats.median, stats.p90, stats.transfers) == (520.0, 540.0, ())
    assert stats.punctual_share == 0.5


def test_the_median_and_p90_come_from_the_arrivals_and_a_failed_day_sorts_above_them():
    week = [date(2026, 10, 26) + timedelta(days=i) for i in range(5)]
    # RE 1 arrival delay, RE 2 departure and arrival delay per day
    delays = [(0, 0, 0), (0, 2, 2), (0, 10, 10), (0, 40, 40), (30, 0, 0)]
    rows: list[Row] = []
    for day, (feeder, dep, arr) in zip(week, delays, strict=True):
        rows += ride(day, "a", "RE1:A", "A", "B", (480, 0), (520, feeder))
        rows += ride(day, "b", "RE2:B2", "B2", "C", (530, dep), (600, arr))
    [stats] = replay([CHANGE], frame(rows), date(2026, 11, 2), NO_GROUPS, frist=610, min_n=5)
    # 10:00, 10:02, 10:10, 10:40 and the missed change of Friday
    assert (stats.n, stats.median, stats.p90) == (5, 610.0, None)
    assert stats.punctual_share == 2 / 5
    assert stats.deadline_share == 3 / 5
    assert stats.cancellation_risk == 0.0
    # 0 - RE 2's delay + 5 on four days (5, 3, -5, -35), 30 - 0 + 5 on Friday
    assert stats.transfers == (TransferStats(risk=0.2, p80=5.0, p90=35.0, p95=35.0),)


def test_after_a_fallback_the_later_transfers_add_no_needed_time():
    # RE 3 from C at 10:10 to D at 11:00 after RE 2
    re3 = Leg(fahrt=3, linie="RE 3", ab_eva="C", ab=610, an_eva="D", an=660)
    rows = frame(
        [
            # Monday: RE 1 12 late misses RE 2; the 09:20 RE 2 reaches C on time by its own plan
            # (10:30), misses RE 3, and the 11:10 RE 3 arrives at D at 12:00
            *ride(MON, "a1", "RE1:A", "A", "B", (480, 0), (520, 12)),
            *ride(MON, "b1", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
            *ride(MON, "b1x", "RE2:B2", "B2", "C", (560, 0), (630, 0)),
            *ride(MON, "c1", "RE3:C", "C", "D", (610, 0), (660, 0)),
            *ride(MON, "c1x", "RE3:C", "C", "D", (670, 0), (720, 0)),
            # Tuesday: everything on time
            *ride(TUE, "a2", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(TUE, "b2", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
            *ride(TUE, "c2", "RE3:C", "C", "D", (610, 0), (660, 0)),
        ]
    )
    [stats] = replay([Connection(legs=(RE1, RE2, re3))], rows, WED, NO_GROUPS, min_n=2)
    assert (stats.n, stats.unabhaengig, stats.median, stats.p90) == (2, False, 660.0, 720.0)
    # transfer 1: needed 17 (Monday) and 5; transfer 2: missed on Monday, but RE 2 and RE 3 never
    # met that day, so only Tuesday's 5 counts as needed
    assert stats.transfers == (
        TransferStats(risk=0.5, p80=17.0, p90=17.0, p95=17.0),
        TransferStats(risk=0.5, p80=5.0, p90=5.0, p95=5.0),
    )


def test_a_leg_past_midnight_matches_and_replays_in_the_same_minutes():
    # RE 1 from A at 23:20 to B at 24:00, RE 2 from B2 at 24:10 to C at 25:00 (00:10 and 01:00
    # of the next morning, counted from the trip day's midnight on both sides)
    late1 = Leg(fahrt=1, linie="RE 1", ab_eva="A", ab=1400, an_eva="B", an=1440)
    late2 = Leg(fahrt=2, linie="RE 2", ab_eva="B2", ab=1450, an_eva="C", an=1500)
    rows = frame(
        [
            *ride(MON, "a1", "RE1:A", "A", "B", (1400, 0), (1440, 0)),
            *ride(MON, "b1", "RE2:B2", "B2", "C", (1450, 0), (1500, 3)),
            *ride(TUE, "a2", "RE1:A", "A", "B", (1400, 0), (1440, 2)),
            *ride(TUE, "b2", "RE2:B2", "B2", "C", (1450, 0), (1500, 0)),
        ]
    )
    [stats] = replay([Connection(legs=(late1, late2))], rows, WED, NO_GROUPS, min_n=1)
    assert (stats.n, stats.median, stats.p90) == (2, 1500.0, 1503.0)
    assert stats.transfers == (TransferStats(risk=0.0, p80=7.0, p90=7.0, p95=7.0),)


def test_no_connections_give_no_statistics():
    assert replay([], FOUR_DAYS, FRI, NO_GROUPS) == []


def test_without_a_sample_day_nothing_is_known():
    [stats] = replay([CHANGE], FOUR_DAYS, MON, NO_GROUPS)
    assert (stats.n, stats.median, stats.cancellation_risk, stats.first_day) == (
        0,
        None,
        None,
        None,
    )
    assert stats.transfers == (TransferStats(risk=None, p80=None, p90=None, p95=None),)


def test_a_leg_matches_the_lower_trip_with_both_planned_times():
    rows = frame(
        [
            *ride(MON, "t2", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(MON, "t1", "RE1:A", "A", "B", (480, 5), (520, 5)),
            *ride(MON, "t0", "RE1:A", "A", "B", (480, 0), (525, 0)),  # arrives at another minute
            *ride(TUE, "t3", "RE1:A", "A", "B", (481, 0), (520, 0)),  # leaves at another minute
        ]
    )
    legs = pl.DataFrame({"key": [7], "ab_eva": ["A"], "ab": [480], "an_eva": ["B"], "an": [520]})
    assert match_legs(legs, rows, NO_GROUPS).to_dicts() == [{"key": 7, "day": MON, "trip": "t1"}]


def test_the_day_types_are_workdays_saturdays_and_sundays_with_holidays():
    assert [day_type(MON), day_type(FRI), day_type(SAT), day_type(date(2026, 11, 8))] == [
        "werktag",
        "werktag",
        "samstag",
        "sonntag",
    ]
    assert day_type(date(2026, 10, 3)) == "sonntag"  # Tag der Deutschen Einheit, a Saturday
    assert day_type(date(2026, 4, 6)) == "sonntag"  # Ostermontag


def test_the_sample_is_the_earlier_days_of_the_same_type():
    days = [
        date(2026, 4, 5),
        date(2026, 4, 6),
        date(2026, 4, 7),
        date(2026, 4, 11),
        date(2026, 4, 19),
    ]
    # a Sunday: Easter Sunday and Easter Monday before it; not the later Sunday, not the Saturday
    assert sample_days(date(2026, 4, 12), days) == [date(2026, 4, 5), date(2026, 4, 6)]
    # a Tuesday: only the Tuesday before it; Easter Monday is a holiday
    assert sample_days(date(2026, 4, 14), days) == [date(2026, 4, 7)]


def test_umstiegszeit_gives_the_quantiles_of_the_arrival_delays_plus_the_slack_at_a_station():
    rows: list[Row] = []
    for i, delay in enumerate([0, 1, 2, 3, 4, 5, 6, 7, 8, None]):
        rows += ride(MON, f"t{i}", "RE1:A", "A", "B", (480, 30), (520, delay))
    rows += ride(MON, "x", "RE1:A", "A", "B", (480, 0), (520, 99, True))  # cancelled: left out
    rows += ride(MON, "y", "RE1:B", "B", "C", (530, 50), (600, 50))  # B's first stop: no arrival
    # sorted 0, 0, 1, ..., 8: the 8th, 9th and 10th of 10 (6, 7, 8), plus 5 minutes of slack
    assert umstiegszeit(frame(rows), "B", NO_GROUPS) == StationTransfer(
        n=10, p80=11.0, p90=12.0, p95=13.0
    )
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0) == StationTransfer(
        n=10, p80=6.0, p90=7.0, p95=8.0
    )
    assert umstiegszeit(frame(rows), "Z", NO_GROUPS) == StationTransfer(
        n=0, p80=None, p90=None, p95=None
    )


def test_umstiegszeit_pools_the_arrivals_at_every_eva_of_the_station_group():
    rows = [
        *ride(MON, "t1", "RE1:A", "A", "B", (480, 0), (520, 2)),
        *ride(MON, "t2", "S1:A", "A", "BS", (480, 0), (520, 4)),
        *ride(MON, "t3", "RE1:A", "A", "Z", (480, 0), (520, 40)),
    ]
    # B2 has no arrival of its own: B and BS are its siblings
    assert umstiegszeit(frame(rows), "B2", SIBLINGS, umstieg_min=0) == StationTransfer(
        n=2, p80=4.0, p90=4.0, p95=4.0
    )
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0) == StationTransfer(
        n=1, p80=2.0, p90=2.0, p95=2.0
    )


def test_a_leg_matches_a_trip_at_a_sibling_eva_of_its_station():
    # the timetable boards at A and alights at B, our S-Bahn trip stops at B's sibling BS
    rows = frame(ride(MON, "s1", "S1:A", "A", "BS", (480, 0), (520, 0)))
    legs = pl.DataFrame({"key": [7], "ab_eva": ["A"], "ab": [480], "an_eva": ["B"], "an": [520]})
    assert match_legs(legs, rows, NO_GROUPS).is_empty()
    assert match_legs(legs, rows, SIBLINGS).to_dicts() == [{"key": 7, "day": MON, "trip": "s1"}]


def test_the_replay_rides_fallbacks_and_cancellations_at_sibling_evas():
    rows = frame(
        [
            # Monday: RE 1 arrives at BS 12 late and misses RE 2 at B2; the next RE 2 leaves from
            # the third sibling B at 09:20 and arrives at 10:33
            *ride(MON, "a1", "RE1:A", "A", "BS", (480, 0), (520, 12)),
            *ride(MON, "b1", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
            *ride(MON, "b1x", "RE2:B2", "B", "C", (560, 0), (630, 3)),
            # Tuesday: on time, RE 2 leaves from BS
            *ride(TUE, "a2", "RE1:A", "A", "BS", (480, 0), (520, 0)),
            *ride(TUE, "b2", "RE2:B2", "BS", "C", (530, 0), (600, 0)),
            # Wednesday: RE 2 is cancelled at BS
            *ride(WED, "a3", "RE1:A", "A", "BS", (480, 0), (520, 0)),
            *ride(WED, "b3", "RE2:B2", "BS", "C", (530, 0, True), (600, 0)),
        ]
    )
    [stats] = replay([CHANGE], rows, THU, SIBLINGS, min_n=3)
    # 10:00, 10:33 and the cancelled Wednesday
    assert (stats.n, stats.median, stats.p90, stats.cancellation_risk) == (3, 633.0, None, 1 / 3)
    # needed 12 - 0 + 5 on Monday and 5 on Tuesday
    assert stats.transfers == (TransferStats(risk=0.5, p80=17.0, p90=17.0, p95=17.0),)
    # without the group table RE 1 never reaches B
    [alone] = replay([CHANGE], rows, THU, NO_GROUPS, min_n=3)
    assert alone.n == 0


def test_the_independent_fallback_is_always_flagged_as_thin():
    # RE 1 ran on Monday and Tuesday, RE 2 only on Wednesday and Thursday: 2 days each, none
    # together, so the legs are combined although each alone reaches the threshold
    rows = frame(
        [
            *ride(MON, "a1", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(TUE, "a2", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(WED, "b3", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
            *ride(THU, "b4", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
        ]
    )
    [stats] = replay([CHANGE], rows, FRI, SIBLINGS, min_n=2)
    assert (stats.n, stats.unabhaengig, stats.wenig_daten) == (2, True, True)


COUPLED = frame(
    [
        # three trips with the same stops and minutes: an S 2 and two S 1 coupled in one train
        *ride(MON, "t1", "S2:A", "A", "B", (480, 0), (520, 4)),
        *ride(MON, "t2", "S1:A", "A", "B", (480, 0), (520, 3)),
        *ride(MON, "t3", "S1:A", "A", "B", (480, 0), (520, 3)),
    ]
)
TIED = {"key": [7], "ab_eva": ["A"], "ab": [480], "an_eva": ["B"], "an": [520]}


def test_a_tie_between_coupled_trains_takes_the_leg_s_line_then_the_lower_trip():
    def pick(**linie: list[str]) -> list[str]:
        return match_legs(pl.DataFrame({**TIED, **linie}), COUPLED, NO_GROUPS)["trip"].to_list()

    assert pick() == ["t1"]  # without a line: the lower trip
    assert pick(linie=["S 1"]) == ["t2"]  # "s1:a" starts with "s1"; then the lower of the two
    assert pick(linie=["RE 9"]) == ["t1"]  # no trip of that line: the lower trip


def test_a_tie_takes_the_trip_of_the_legs_train_type_before_the_lower_trip():
    # two different trains at the same stops and minutes, as the feed's "IC 55" and "ICE 43" are
    # in our data: IC 2441 and ICE 204 (neither name starts with the leg's)
    rows = frame(
        [
            *ride(MON, "t1", "ICE 204:X", "A", "B", (480, 0), (520, 9)),
            *ride(MON, "t2", "IC 2441:Y", "A", "B", (480, 0), (520, 3)),
        ]
    )
    legs = pl.DataFrame(
        {
            "key": [1, 2, 3],
            "ab_eva": ["A"] * 3,
            "ab": [480] * 3,
            "an_eva": ["B"] * 3,
            "an": [520] * 3,
            "linie": ["IC 55", "ICE 43", "RE 9"],
        }
    )
    assert match_legs(legs, rows, NO_GROUPS).select("key", "trip").rows() == [
        (1, "t2"),  # "IC" is not "ICE"
        (2, "t1"),
        (3, "t1"),  # no train of its type: the lower trip
    ]


def test_the_line_prefix_still_decides_between_trips_of_the_legs_type():
    rows = frame(
        [
            *ride(MON, "t1", "ICE 204:X", "A", "B", (480, 0), (520, 0)),
            *ride(MON, "t2", "ICE 43:Y", "A", "B", (480, 0), (520, 0)),
        ]
    )
    legs = pl.DataFrame(
        {
            "key": [1],
            "ab_eva": ["A"],
            "ab": [480],
            "an_eva": ["B"],
            "an": [520],
            "linie": ["ICE 43"],
        }
    )
    assert match_legs(legs, rows, NO_GROUPS)["trip"].to_list() == ["t2"]


def test_connections_that_matched_the_same_past_trips_on_every_day_have_equal_trips():
    # other names, same stops and minutes: the same trains in the data
    other = Connection(
        legs=(replace(RE1, fahrt=7, linie="RB 7"), replace(RE2, fahrt=8, linie="RB 8"))
    )
    for min_n in (3, 15):  # a day-by-day replay, and the legs combined as independent
        same, twin, shorter = (
            s.trips
            for s in replay(
                [CHANGE, other, Connection(legs=(RE1,))], FOUR_DAYS, FRI, NO_GROUPS, min_n=min_n
            )
        )
        assert same == twin != shorter
        assert hash(same) == hash(twin)
        assert same[0][0] == (MON, "a1")  # per leg, per day
        assert len(same) == 2 and len(shorter) == 1


def test_a_connection_without_a_match_has_empty_trips():
    [stats] = replay([CHANGE], FOUR_DAYS, MON, NO_GROUPS)
    assert stats.trips == ((), ())


def test_the_replay_matches_a_coupled_train_by_the_leg_s_line():
    rows = frame(
        [
            *ride(MON, "a", "RB9:A", "A", "B", (480, 0), (520, 10)),
            *ride(MON, "b", "RE1:A", "A", "B", (480, 0), (520, 0)),
        ]
    )
    [stats] = replay([Connection(legs=(RE1,))], rows, TUE, NO_GROUPS, min_n=1)
    assert stats.median == 520.0  # the RE 1, not the lower trip "a" of the RB 9


def test_a_leg_takes_only_trains_of_its_own_type_once_it_has_found_one():
    rows = frame(
        [
            # Monday: both trains; Tuesday: only the ICE; Wednesday: both; Thursday: only the IC
            *ride(MON, "m1", "ICE 204:X", "A", "B", (480, 0), (520, 9)),
            *ride(MON, "m2", "IC 2441:Y", "A", "B", (480, 0), (520, 3)),
            *ride(TUE, "u1", "ICE 204:X", "A", "B", (480, 0), (520, 8)),
            *ride(WED, "w1", "ICE 204:X", "A", "B", (480, 0), (520, 7)),
            *ride(WED, "w2", "IC 2441:Y", "A", "B", (480, 0), (520, 2)),
            *ride(THU, "h2", "IC 2441:Y", "A", "B", (480, 0), (520, 1)),
        ]
    )
    legs = pl.DataFrame(
        {
            "key": [1, 2],
            "ab_eva": ["A"] * 2,
            "ab": [480] * 2,
            "an_eva": ["B"] * 2,
            "an": [520] * 2,
            "linie": ["IC 55", "ICE 43"],
        }
    )
    found = match_legs(legs, rows, NO_GROUPS)
    assert found.filter(pl.col("key") == 1).select("day", "trip").rows() == [
        (MON, "m2"),
        (WED, "w2"),
        (THU, "h2"),  # not Tuesday: no IC that day, and the ICE is another train
    ]
    assert found.filter(pl.col("key") == 2).select("day", "trip").rows() == [
        (MON, "m1"),
        (TUE, "u1"),
        (WED, "w1"),
    ]


def test_a_leg_whose_type_never_occurs_still_matches_by_the_old_order():
    # RE 9 is "OE" in the data, and a numbered EC "27" has no letters at all
    rows = frame(
        [
            *ride(MON, "t2", "OE 1:X", "A", "B", (480, 0), (520, 0)),
            *ride(MON, "t1", "ICE 9:Y", "A", "B", (480, 0), (520, 0)),
            *ride(TUE, "t3", "OE 1:X", "A", "B", (480, 0), (520, 0)),
            *ride(MON, "k2", "27:Z", "C", "D", (480, 0), (520, 0)),
            *ride(MON, "k1", "ICE 9:Z", "C", "D", (480, 0), (520, 0)),
        ]
    )
    legs = pl.DataFrame(
        {
            "key": [1, 2],
            "ab_eva": ["A", "C"],
            "ab": [480, 480],
            "an_eva": ["B", "D"],
            "an": [520, 520],
            "linie": ["RE 9", "27"],
        }
    )
    assert match_legs(legs, rows, NO_GROUPS).select("key", "day", "trip").rows() == [
        (1, MON, "t1"),  # no OE-like train: the lower trip as before
        (1, TUE, "t3"),
        (2, MON, "k2"),  # "27" has the empty type, like "27:Z"
    ]


def test_the_arrivals_of_a_replay_sum_to_one_minus_the_failed_and_the_cancelled_share():
    # Monday 10:33, then the failed Tuesday and the cancelled Wednesday
    [stats] = replay([CHANGE], FOUR_DAYS, FRI, NO_GROUPS, min_n=3)
    assert stats.arrivals == ((633, 1 / 3),)
    assert sum(s for _, s in stats.arrivals) == pytest.approx(1 - 2 / 3)


def test_the_arrivals_of_independent_legs_sum_to_one_minus_the_failed_and_the_cancelled_share():
    # as in the independent test above: 10:00 and 10:02 twice each of 12 combinations
    [stats] = replay([CHANGE], FOUR_DAYS, FRI, NO_GROUPS)
    assert stats.unabhaengig
    assert stats.arrivals == ((600, 2 / 12), (602, 2 / 12))
    assert sum(s for _, s in stats.arrivals) == pytest.approx(1 - (4 + 4) / 12)


@pytest.mark.parametrize("min_n", [1, 15])
def test_staying_on_board_into_the_trains_next_piece_needs_no_slack(min_n: int):
    # RE 11 cut in two at N: G 09:07 -> N 10:40, then N 10:41 -> E 10:50 as another trip; both on
    # time, the 1-minute plan holds with a slack of 5 (a day-by-day replay and as independent)
    first = Leg(61, "RE 11", "G", 547, "N", 640)
    second = Leg(62, "RE 11", "N", 641, "E", 650, durch=True)
    rows = frame(
        [
            *ride(MON, "p1", "RE11:G", "G", "N", (547, 0), (640, 0)),
            *ride(MON, "p2", "RE11:N", "N", "E", (641, 0), (650, 0)),
        ]
    )
    [stats] = replay([Connection(legs=(first, second))], rows, TUE, NO_GROUPS, min_n=min_n)
    # one train without a change: a thin sample keeps its days and is only flagged
    assert (stats.n, stats.median, stats.unabhaengig) == (1, 650.0, False)
    assert stats.wenig_daten == (min_n > 1)
    assert stats.transfers == (TransferStats(risk=0.0, p80=0.0, p90=0.0, p95=0.0),)


def test_combined_as_independent_staying_on_board_is_never_missed():
    # RE 1, the change to RE 2 at B, and RE 2 on as a new trip C 10:01 -> D 10:10. Tuesday's
    # RE 2 is 10 late at C and so is its second piece; paired with Monday's on-time second piece
    # the stay on board would be "missed", though it is the same train
    on = Leg(fahrt=3, linie="RE 2", ab_eva="C", ab=601, an_eva="D", an=610, durch=True)
    rows = frame(
        [
            *ride(MON, "a1", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(MON, "b1", "RE2:B2", "B2", "C", (530, 0), (600, 0)),
            *ride(MON, "c1", "RE2:C", "C", "D", (601, 0), (610, 0)),
            *ride(TUE, "a2", "RE1:A", "A", "B", (480, 0), (520, 0)),
            *ride(TUE, "b2", "RE2:B2", "B2", "C", (530, 0), (600, 10)),
            *ride(TUE, "c2", "RE2:C", "C", "D", (601, 10), (610, 10)),
        ]
    )
    [stats] = replay([Connection(legs=(RE1, RE2, on))], rows, WED, NO_GROUPS)
    assert (stats.n, stats.unabhaengig) == (2, True)
    assert [t.risk for t in stats.transfers] == [0.0, 0.0]
    assert sum(s for _, s in stats.arrivals) == pytest.approx(1)


def test_a_connection_without_history_has_no_arrivals():
    [stats] = replay([CHANGE], FOUR_DAYS, date(2026, 11, 1), NO_GROUPS)
    assert (stats.n, stats.arrivals) == (0, ())


def test_umstiegszeit_counts_only_the_arrivals_of_a_line_or_a_category():
    rows = [
        *ride(MON, "t1", "RE1:A", "A", "B", (480, 0), (520, 2)),
        *ride(MON, "t2", "RE1:A", "A", "B", (480, 0), (520, 4)),
        *ride(MON, "t3", "ICE9:A", "A", "B", (480, 0), (520, 10)),
        *ride(MON, "t4", "S1:A", "A", "B", (480, 0), (520, 20)),
    ]
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0).n == 4
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0, linie="RE1:A").n == 2
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0, kategorie="fern") == (
        StationTransfer(n=1, p80=10.0, p90=10.0, p95=10.0)
    )
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, umstieg_min=0, kategorie="regional").n == 3
    both_filters = umstiegszeit(
        frame(rows), "B", NO_GROUPS, linie="ICE9:A", kategorie="regional", umstieg_min=0
    )
    assert both_filters.n == 0
    assert umstiegszeit(frame(rows), "B", NO_GROUPS, linie="XX1:A").n == 0
