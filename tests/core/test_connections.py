from collections.abc import Set as AbstractSet
from datetime import date
from typing import Literal

import polars as pl
import pytest

from core.categories import FERN, REGIONAL
from core.connections import MAX_WARTEN_MIN, Connection, Leg, find_connections

DAY = date(2026, 11, 13)
OTHER_DAY = date(2026, 11, 14)

# (fahrt, linie, kategorie, tage)
FAHRTEN = [
    (1, "RE 1", REGIONAL, [DAY]),  # A 08:00 -> B 08:40 -> D 09:20
    (2, "RE 2", REGIONAL, [DAY]),  # B2 08:50 -> C 10:00; B2 is in B's group
    (3, "ICE", FERN, [DAY]),  # A 08:20 -> C 09:30, direct and fast
    (4, "RE 3", REGIONAL, [DAY]),  # A 07:50 -> C 10:40, direct and slow
    (5, "RE 4", REGIONAL, [DAY]),  # B 08:43 -> C 09:58, 3 minutes after RE 1 reaches B
    (6, "RB 6", REGIONAL, [DAY]),  # D 09:30 -> F 10:00
    (7, "RB 7", REGIONAL, [DAY]),  # F 10:10 -> E 10:50
    (8, "RE 5", REGIONAL, [DAY]),  # A 08:25 -> C 10:20
    (10, "ICE", FERN, [OTHER_DAY]),  # A 08:05 -> C 09:00, but not on DAY
]  # fmt: skip

# (fahrt, eva, gruppe, an, ab)
HALTE = [
    (1, "A", "A", None, 480), (1, "B", "B", 520, 522), (1, "D", "D", 560, None),
    (2, "B2", "B", None, 530), (2, "C", "C", 600, None),
    (3, "A", "A", None, 500), (3, "C", "C", 570, None),
    (4, "A", "A", None, 470), (4, "C", "C", 640, None),
    (5, "B", "B", None, 523), (5, "C", "C", 598, None),
    (6, "D", "D", None, 570), (6, "F", "F", 600, None),
    (7, "F", "F", None, 610), (7, "E", "E", 650, None),
    (8, "A", "A", None, 505), (8, "C", "C", 620, None),
    (10, "A", "A", None, 485), (10, "C", "C", 540, None),
]  # fmt: skip


def fahrten(rows: list[tuple[int, str, str, list[date]]] = FAHRTEN) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "fahrt": pl.Int32,
            "linie": pl.String,
            "kategorie": pl.String,
            "tage": pl.List(pl.Date),
        },
        orient="row",
    )


def halte(rows: list[tuple[int, str, str, int | None, int | None]] = HALTE) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "fahrt": pl.Int32,
            "eva": pl.String,
            "gruppe": pl.String,
            "an": pl.Int16,
            "ab": pl.Int16,
        },
        orient="row",
    )


RE1_TO_B = Leg(fahrt=1, linie="RE 1", ab_eva="A", ab=480, an_eva="B", an=520)
RE2_TO_C = Leg(fahrt=2, linie="RE 2", ab_eva="B2", ab=530, an_eva="C", an=600)
ICE_TO_C = Leg(fahrt=3, linie="ICE", ab_eva="A", ab=500, an_eva="C", an=570)
RE3_TO_C = Leg(fahrt=4, linie="RE 3", ab_eva="A", ab=470, an_eva="C", an=640)
RE5_TO_C = Leg(fahrt=8, linie="RE 5", ab_eva="A", ab=505, an_eva="C", an=620)


def search(
    *,
    fahrten_df: pl.DataFrame | None = None,
    halte_df: pl.DataFrame | None = None,
    von: AbstractSet[str] = frozenset({"A"}),
    nach: AbstractSet[str] = frozenset({"C"}),
    start: int = 470,
    ende: int = 510,
    bezug: Literal["ab", "an"] = "ab",
    umstieg_min: int = 5,
    max_umstiege: int = 2,
    kategorien: set[str] | None = None,
) -> list[Connection]:
    return find_connections(
        fahrten() if fahrten_df is None else fahrten_df,
        halte() if halte_df is None else halte_df,
        DAY,
        von,
        nach,
        start,
        ende,
        bezug=bezug,
        umstieg_min=umstieg_min,
        max_umstiege=max_umstiege,
        kategorien=kategorien,
    )


def test_every_train_leaving_in_the_window_gives_a_row_unless_a_later_one_is_an_hour_faster():
    # RE 1 needs a change to RE 2, the ICE is the fastest and RE 5 leaves last; RE 3 (07:50 ->
    # 10:40) drops, since the ICE leaves later and arrives 70 minutes earlier; the ICE of another
    # day is out
    assert search() == [
        Connection(legs=(RE1_TO_B, RE2_TO_C)),
        Connection(legs=(ICE_TO_C,)),
        Connection(legs=(RE5_TO_C,)),
    ]


# Köln Hbf -> Dortmund Hbf on 2026-11-12 as DB lists it from 08:00: (fahrt, linie, stops)
KOELN = [
    (31, "RE 6", [("K", None, 487), ("D", 593, None)]),  # 08:07 -> 09:53, slow and direct
    (32, "FLX", [("K", None, 494), ("D", 567, None)]),  # 08:14 -> 09:27
    (33, "RE 7", [("K", None, 501), ("W", 540, None)]),  # 08:21 -> Wuppertal 09:00
    (34, "RE 4", [("W", None, 548), ("D", 590, None)]),  # Wuppertal 09:08 -> 09:50
    (35, "ICE", [("K", None, 505), ("D", 581, None)]),  # 08:25 -> 09:41
]


Train = tuple[int, str, list[tuple[str, int | None, int | None]]]  # fahrt, linie, (eva, an, ab)


def run(
    trains: list[Train],
    von: set[str],
    nach: set[str],
    start: int,
    ende: int,
    *,
    gruppe: dict[str, str] | None = None,
    bezug: Literal["ab", "an"] = "ab",
) -> list[Connection]:
    """A search on `trains` alone; an EVA is its own group unless `gruppe` names another."""
    groups = gruppe or {}
    stops = [(f, e, groups.get(e, e), an, ab) for f, _, rows in trains for e, an, ab in rows]
    return search(
        fahrten_df=fahrten([(f, linie, REGIONAL, [DAY]) for f, linie, _ in trains]),
        halte_df=halte(stops),
        von=frozenset(von),
        nach=frozenset(nach),
        start=start,
        ende=ende,
        bezug=bezug,
    )


def koeln(
    *extra: Train, start: int = 480, ende: int = 570, bezug: Literal["ab", "an"] = "ab"
) -> list[Connection]:
    return run([*KOELN, *extra], {"K"}, {"D"}, start, ende, bezug=bezug)


def koeln_rows(found: list[Connection]) -> list[tuple[int, int, list[str]]]:
    return [(c.ab, c.an, [leg.linie for leg in c.legs]) for c in found]


KOELN_ROWS = [
    (487, 593, ["RE 6"]),
    (494, 567, ["FLX"]),
    (501, 590, ["RE 7", "RE 4"]),
    (505, 581, ["ICE"]),
]


def test_a_slow_direct_train_and_a_change_stay_beside_the_faster_trains():
    # RE 6 arrives 26 minutes after the later FLX, well within the hour
    assert koeln_rows(koeln()) == KOELN_ROWS


@pytest.mark.parametrize(
    ("ab", "an", "kept"), [(482, 626, True), (482, 627, False), (494, 627, False)]
)
def test_a_row_drops_when_a_train_leaving_no_earlier_arrives_an_hour_earlier(
    ab: int, an: int, kept: bool
):
    # RB 9 leaves at `ab` and arrives at `an`; the FLX leaves at 08:14 and arrives at 09:27, 59
    # minutes earlier than 10:26 (kept) and 60 minutes earlier than 10:27 (dropped), also when
    # RB 9 leaves at 08:14 with it
    slow = (36, "RB 9", [("K", None, ab), ("D", an, None)])
    assert koeln_rows(koeln(slow)) == [(ab, an, ["RB 9"])] * kept + KOELN_ROWS


@pytest.mark.parametrize(("ab", "kept"), [(446, True), (445, False)])
def test_bezug_an_drops_a_row_when_one_arriving_no_later_leaves_an_hour_later(ab: int, kept: bool):
    # by arrival from 09:20 to 10:00: RB 9 leaves at `ab` and arrives at 09:55; the ICE arrives
    # earlier and leaves at 08:25, 59 minutes after 07:26 (kept) and 60 after 07:25 (dropped)
    slow = (36, "RB 9", [("K", None, ab), ("D", 595, None)])
    found = koeln(slow, start=560, ende=600, bezug="an")
    assert koeln_rows(found) == [(ab, 595, ["RB 9"])] * kept + KOELN_ROWS


def test_a_feeder_out_and_back_to_the_start_is_no_row():
    # S 1 leaves K at 09:20 for X and comes back at 09:34 for the ICE at 09:40, which itself
    # leaves after the window; the loop through K is no connection
    out = (36, "S 1", [("K", None, 560), ("X", 563, None)])
    back = (37, "S 1", [("X", None, 570), ("K", 574, None)])
    later = (38, "ICE", [("K", None, 580), ("D", 650, None)])
    assert koeln_rows(koeln(out, back, later)) == KOELN_ROWS


def test_no_row_sits_through_the_start_on_a_later_train():
    # S 1 leaves K at 09:15 for Y; RE 1 runs Y 09:25 -> X -> K 09:35 -> D 10:40, so S 1 + RE 1
    # would pass K seated; RE 1 itself leaves K after the window
    out = (36, "S 1", [("K", None, 555), ("Y", 560, None)])
    re1 = (37, "RE 1", [("Y", None, 565), ("X", 570, 570), ("K", 575, 576), ("D", 640, None)])
    assert koeln_rows(koeln(out, re1)) == KOELN_ROWS


def test_bezug_an_no_row_sits_through_the_destination():
    # RE 1 runs K 07:00 -> D 08:00 -> Y 08:10 and RB 2 Y 08:20 -> D 08:30, so RE 1 + RB 2 would
    # pass D seated; arrivals from 08:20 to 08:40 hold only RB 2's
    re1 = (41, "RE 1", [("K", None, 420), ("D", 480, 481), ("Y", 490, None)])
    rb2 = (42, "RB 2", [("Y", None, 500), ("D", 510, None)])
    assert run([re1, rb2], {"K"}, {"D"}, 500, 520, bezug="an") == []


def test_no_change_in_the_destination_group():
    # RE 1 reaches D2, a sibling of D, and S 1 runs on from D2 to D: a change at the destination
    re1 = (40, "RE 1", [("K", None, 482), ("D2", 540, None)])
    s1 = (41, "S 1", [("D2", None, 545), ("D", 550, None)])
    assert run([re1, s1], {"K"}, {"D"}, 480, 570, gruppe={"D2": "D"}) == []


def test_no_change_onto_a_train_that_also_leaves_the_start():
    # S 1 leaves K at 09:20 for X; RE 1 leaves K itself at 09:35, after the window, and X at 09:40
    out = (36, "S 1", [("K", None, 560), ("X", 563, None)])
    re1 = (37, "RE 1", [("K", None, 575), ("X", 580, 580), ("D", 640, None)])
    assert koeln_rows(koeln(out, re1)) == KOELN_ROWS


def test_no_change_onto_a_train_that_left_another_start_station_before():
    # RE 1 runs K1 08:00 -> B 08:11 -> Z 08:20 -> K2 08:31 -> Y; S 1 runs K2 08:02 -> B 08:06.
    # S 1 + RE 1 is no row, as RE 1 left K1 before, though it leaves K2 only later
    stops = [
        ("K1", None, 480),
        ("B", 490, 491),
        ("Z", 500, 501),
        ("K2", 510, 511),
        ("Y", 520, None),
    ]
    re1 = (50, "RE 1", stops)
    s1 = (51, "S 1", [("K2", None, 482), ("B", 486, None)])
    assert run([re1, s1], {"K1", "K2"}, {"Z"}, 470, 490) == [
        Connection(legs=(Leg(50, "RE 1", "K1", 480, "Z", 500),))
    ]


def test_bezug_an_no_change_off_a_train_that_also_reaches_the_destination():
    # RE 1 runs K 07:00 -> Y 07:30 -> D 08:00, before the window; RB 2 runs Y 07:40 -> D 08:30
    re1 = (41, "RE 1", [("K", None, 420), ("Y", 450, 450), ("D", 480, None)])
    rb2 = (42, "RB 2", [("Y", None, 460), ("D", 510, None)])
    assert run([re1, rb2], {"K"}, {"D"}, 500, 520, bezug="an") == []


def test_each_last_train_gives_one_row_the_one_departing_latest():
    # S 2 also reaches RE 4 at W, but leaves K 16 minutes before RE 7; its lower fahrt id must
    # not win
    feeder = (30, "S 2", [("K", None, 485), ("W", 520, None)])
    assert koeln_rows(koeln(feeder)) == KOELN_ROWS


def test_on_equal_times_fewer_transfers_win():
    # RB 8 leaves K with RE 7 at 08:21 and reaches RE 4 by S 9: the same last train at the same
    # times with two changes instead of one; RB 8's lower fahrt id must not win
    rb8 = (30, "RB 8", [("K", None, 501), ("V", 515, None)])
    s9 = (39, "S 9", [("V", None, 520), ("W", 535, None)])
    assert koeln_rows(koeln(rb8, s9)) == KOELN_ROWS


def test_of_one_last_train_fewer_transfers_win_over_an_earlier_arrival():
    # both leave K at 08:21 for RE 4 (R 08:38 -> D 08:50 -> Q 09:01 -> D2 09:20): RB 1 changes at
    # Q and arrives at D2 at 09:20, RB 2 changes twice and arrives at D at 08:50
    rb1 = (50, "RB 1", [("K", None, 501), ("Q", 520, None)])
    rb2 = (51, "RB 2", [("K", None, 501), ("P", 505, None)])
    s3 = (52, "S 3", [("P", None, 510), ("R", 513, None)])
    re4 = (53, "RE 4", [("R", None, 518), ("D", 530, 530), ("Q", 540, 541), ("D2", 560, None)])
    found = run([rb1, rb2, s3, re4], {"K"}, {"D", "D2"}, 480, 570)
    assert found == [
        Connection(legs=(Leg(50, "RB 1", "K", 501, "Q", 520), Leg(53, "RE 4", "Q", 541, "D2", 560)))
    ]


def test_of_one_last_train_on_equal_times_and_transfers_the_lower_fahrt_wins():
    # RB 7 (fahrt 37) runs like RE 7 (fahrt 33) and also reaches RE 4
    twin = (37, "RB 7", [("K", None, 501), ("W", 540, None)])
    assert koeln_rows(koeln(twin)) == KOELN_ROWS


def test_a_train_calling_at_two_start_stations_is_boarded_where_it_needs_fewer_changes():
    # RE 1 runs K1 08:00 -> B 08:10 -> K2 08:20 -> Z 10:00; from B, S 2 reaches Z at 09:50. From
    # K1 the row would need the change at B (RE 1 may not pass K2), from K2 it is direct
    re1 = (50, "RE 1", [("K1", None, 480), ("B", 490, 491), ("K2", 500, 501), ("Z", 600, None)])
    s2 = (51, "S 2", [("B", None, 496), ("Z", 590, None)])
    assert run([re1, s2], {"K1", "K2"}, {"Z"}, 470, 510) == [
        Connection(legs=(Leg(50, "RE 1", "K2", 501, "Z", 600),))
    ]


def test_each_first_train_takes_the_fewest_transfers_before_the_earliest_arrival():
    # RE 9 runs A 08:00 -> B 08:40 -> C 10:50; changing at B to RE 2 would arrive at 10:00
    through = (9, "RE 9", REGIONAL, [DAY])
    rows = [*HALTE, (9, "A", "A", None, 480), (9, "B", "B", 520, 522), (9, "C", "C", 650, None)]
    found = search(
        fahrten_df=fahrten([*FAHRTEN, through]), halte_df=halte(rows), kategorien={REGIONAL}
    )
    nine = Leg(fahrt=9, linie="RE 9", ab_eva="A", ab=480, an_eva="C", an=650)
    assert Connection(legs=(nine,)) in found


def test_the_kategorien_filter_keeps_only_those_trains():
    # without the ICE nothing arrives an hour before RE 3, so it stays
    assert search(kategorien={REGIONAL}) == [
        Connection(legs=(RE3_TO_C,)),
        Connection(legs=(RE1_TO_B, RE2_TO_C)),
        Connection(legs=(RE5_TO_C,)),
    ]
    assert search(kategorien={FERN}) == [Connection(legs=(ICE_TO_C,))]


def test_a_transfer_may_change_to_another_eva_of_the_same_group():
    [change] = [c for c in search(kategorien={REGIONAL}) if c.umstiege]
    assert change.legs[0].an_eva == "B" and change.legs[1].ab_eva == "B2"
    assert change.umstiege == 1


def test_without_the_group_the_change_from_b_to_b2_is_impossible():
    apart = [(f, e, "B2" if e == "B2" else g, an, ab) for f, e, g, an, ab in HALTE]
    assert search(halte_df=halte(apart), kategorien={REGIONAL}) == [
        Connection(legs=(RE3_TO_C,)),
        Connection(legs=(RE5_TO_C,)),
    ]


def test_a_transfer_needs_the_slack_between_arrival_and_departure():
    # RE 4 leaves B 3 minutes after RE 1 arrives: too short at 5 minutes, enough at 3
    re4 = Leg(fahrt=5, linie="RE 4", ab_eva="B", ab=523, an_eva="C", an=598)
    assert search(kategorien={REGIONAL}, umstieg_min=3) == [
        Connection(legs=(RE3_TO_C,)),
        Connection(legs=(RE1_TO_B, re4)),
        Connection(legs=(RE5_TO_C,)),
    ]


def test_each_first_train_gives_one_connection_the_one_arriving_earliest():
    # at 3 minutes RE 1 reaches C with RE 4 (09:58) and with RE 2 (10:00): only RE 4 is listed
    found = search(kategorien={REGIONAL}, umstieg_min=3)
    assert [[leg.fahrt for leg in c.legs] for c in found if c.legs[0].fahrt == 1] == [[1, 5]]


def test_max_umstiege_limits_the_number_of_changes():
    two = search(nach={"E"}, max_umstiege=2)
    assert [c.umstiege for c in two] == [2]
    assert [leg.fahrt for leg in two[0].legs] == [1, 6, 7]
    assert (two[0].ab, two[0].an) == (480, 650)
    assert search(nach={"E"}, max_umstiege=1) == []


def test_the_default_allows_two_changes():
    assert [c.umstiege for c in search(nach={"E"})] == [2]


def test_bezug_an_takes_the_arrivals_in_the_window():
    # arrivals at C between 09:50 and 10:10: RE 1 with RE 2 at 10:00; RE 4 (09:58) is out of
    # reach at 5 minutes; the ICE arrives too early, RE 5 too late
    found = search(start=590, ende=610, bezug="an")
    assert found == [Connection(legs=(RE1_TO_B, RE2_TO_C))]


def test_bezug_an_gives_each_last_train_the_connection_departing_latest():
    # RE 8 (A 07:20 -> B 08:00) reaches both RE 4 and RE 2 at B; RE 2 is also reached from RE 1,
    # which leaves A 40 minutes later, so RE 2 is listed with RE 1 and RE 4 with RE 8
    feeder = (9, "RE 8", REGIONAL, [DAY])
    rows = [*HALTE, (9, "A", "A", None, 440), (9, "B", "B", 480, None)]
    trains = fahrten([*FAHRTEN, feeder])
    found = search(fahrten_df=trains, halte_df=halte(rows), start=590, ende=610, bezug="an")
    re8 = Leg(fahrt=9, linie="RE 8", ab_eva="A", ab=440, an_eva="B", an=480)
    re4 = Leg(fahrt=5, linie="RE 4", ab_eva="B", ab=523, an_eva="C", an=598)
    assert found == [Connection(legs=(re8, re4)), Connection(legs=(RE1_TO_B, RE2_TO_C))]
    # by departure from 07:20 each of RE 8, RE 3 and RE 1 is a first train with its fastest
    by_departure = search(fahrten_df=trains, halte_df=halte(rows), start=440, ende=480)
    assert [[leg.fahrt for leg in c.legs] for c in by_departure] == [[9, 5], [4], [1, 2]]


def test_on_equal_times_and_transfers_the_scan_takes_the_lower_fahrt():
    # IC 13 reaches B at 08:40, where the twins IC 11 and IC 12 leave at 08:50 for C
    trains = [(13, "IC", FERN, [DAY]), (12, "IC", FERN, [DAY]), (11, "IC", FERN, [DAY])]
    rows = [*HALTE, (13, "A", "A", None, 485), (13, "B", "B", 520, None)]
    rows += [(12, "B", "B", None, 530), (12, "C", "C", 600, None)]
    rows += [(11, "B", "B", None, 530), (11, "C", "C", 600, None)]
    found = search(fahrten_df=fahrten([*FAHRTEN, *trains]), halte_df=halte(rows), kategorien={FERN})
    assert found == [
        Connection(legs=(Leg(13, "IC", "A", 485, "B", 520), Leg(11, "IC", "B", 530, "C", 600))),
        Connection(legs=(ICE_TO_C,)),
    ]


def test_von_and_nach_are_sets_of_evas():
    assert search(von={"A", "D"}, nach={"C", "F"}, start=560, ende=600) == [
        Connection(legs=(Leg(6, "RB 6", "D", 570, "F", 600),))
    ]


def test_nothing_departs_in_the_window():
    assert search(start=600, ende=660) == []


def wait_at_w(*re34: tuple[int, int]) -> list[Connection]:
    """S 5 from A at 09:30 to W at 09:50, then the RE 34 trains (departure at W, arrival at Z)."""
    trains = [(21, "S 5", REGIONAL, [DAY])]
    trains += [(22 + k, "RE 34", REGIONAL, [DAY]) for k in range(len(re34))]
    stops: list[tuple[int, str, str, int | None, int | None]] = [
        (21, "A", "A", None, 570),
        (21, "W", "W", 590, None),
    ]
    for k, (ab, an) in enumerate(re34):
        stops += [(22 + k, "W", "W", None, ab), (22 + k, "Z", "Z", an, None)]
    return search(
        fahrten_df=fahrten(trains),
        halte_df=halte(stops),
        nach=frozenset({"Z"}),
        start=560,
        ende=580,
    )


def test_a_transfer_may_wait_at_most_max_warten_min():
    assert [c.legs[1].ab for c in wait_at_w((590 + MAX_WARTEN_MIN, 800))] == [710]
    assert wait_at_w((591 + MAX_WARTEN_MIN, 800)) == []
    assert wait_at_w((1150, 1250)) == []  # 19:10, a wait of 9 hours


def test_a_faster_train_after_the_longest_wait_does_not_hide_one_within_it():
    # the 19:10 RE 34 arrives first but leaves too late; the 10:20 one is taken
    found = wait_at_w((620, 1300), (1150, 1250))
    assert [(c.legs[1].ab, c.an) for c in found] == [(620, 1300)]


# A at 08:00 to Z at 09:00, and A at 08:10 to Z at 15:00, more than 6 hours after the window
SHORT = (41, "RE 1", [("A", None, 480), ("Z", 540, None)])
LONG = (42, "IC 2", [("A", None, 490), ("Z", 900, None)])


def test_beside_a_connection_within_6_hours_no_longer_one_is_searched():
    assert [c.legs[0].linie for c in run([SHORT, LONG], {"A"}, {"Z"}, 480, 510)] == ["RE 1"]
    # by arrival: the IC reaches Z at 08:50 from A at 01:40, more than 6 hours before the window
    early = (44, "IC 4", [("A", None, 100), ("Z", 530, None)])
    found = run([SHORT, early], {"A"}, {"Z"}, 520, 550, bezug="an")
    assert [c.legs[0].linie for c in found] == ["RE 1"]


def test_without_a_connection_within_6_hours_one_within_12_hours_is_found():
    assert [c.legs[0].linie for c in run([LONG], {"A"}, {"Z"}, 480, 510)] == ["IC 2"]
    # by arrival: the IC arrives at 15:00, it left more than 6 hours before the window
    found = run([LONG], {"A"}, {"Z"}, 880, 910, bezug="an")
    assert [c.legs[0].linie for c in found] == ["IC 2"]
    far = (43, "IC 3", [("A", None, 480), ("Z", 1300, None)])  # 13 hours after the window
    assert run([far], {"A"}, {"Z"}, 480, 510) == []


# RE 11 as the feed cuts it: G 09:07 -> N 10:40, then a new trip N 10:41 -> E 10:50, which
# continues the first; an ICE reaches G from K, and an RB runs G 09:10 -> E 11:30
SPLIT = [
    (60, "ICE", [("K", None, 516), ("G", 536, None)]),
    (61, "RE 11", [("G", None, 547), ("N", 640, None)]),
    (62, "RE 11", [("N", None, 641), ("E", 650, None)]),
    (64, "RB 4", [("G", None, 550), ("E", 690, None)]),
]
PIECE1 = Leg(61, "RE 11", "G", 547, "N", 640)
PIECE2 = Leg(62, "RE 11", "N", 641, "E", 650, durch=True)


def split(
    von: str,
    start: int,
    ende: int,
    *,
    trains: list[Train] = SPLIT,
    nach: str = "E",
    weiter: dict[int, int] | None = None,
    bezug: Literal["ab", "an"] = "ab",
    umstieg_min: int = 5,
) -> list[Connection]:
    """A search on `trains`; `weiter` is the column of the links, None leaves it out."""
    trips = fahrten([(f, linie, REGIONAL, [DAY]) for f, linie, _ in trains])
    if weiter is not None:
        links = pl.col("fahrt").replace_strict(weiter, default=None, return_dtype=pl.Int32)
        trips = trips.with_columns(weiter=links)
    stops = [(f, e, e, an, ab) for f, _, rows in trains for e, an, ab in rows]
    return search(
        fahrten_df=trips,
        halte_df=halte(stops),
        von=frozenset({von}),
        nach=frozenset({nach}),
        start=start,
        ende=ende,
        bezug=bezug,
        umstieg_min=umstieg_min,
    )


@pytest.mark.parametrize(("bezug", "start", "ende"), [("ab", 545, 548), ("an", 645, 655)])
def test_a_train_the_feed_cuts_in_two_is_one_ride_without_a_change(
    bezug: Literal["ab", "an"], start: int, ende: int
):
    # one minute at N is below the 5-minute slack, but staying on board is no change
    found = split("G", start, ende, weiter={61: 62}, bezug=bezug)
    assert found == [Connection(legs=(PIECE1, PIECE2))]
    assert found[0].umstiege == 0


@pytest.mark.parametrize("weiter", [None, {}])
def test_without_the_link_the_two_pieces_are_a_change_that_needs_the_slack(
    weiter: dict[int, int] | None,
):
    # without the column, or with it empty, the 1-minute change at N needs a slack of 1
    assert split("G", 545, 548, weiter=weiter) == []
    [found] = split("G", 545, 548, weiter=weiter, umstieg_min=1)
    assert found == Connection(legs=(PIECE1, Leg(62, "RE 11", "N", 641, "E", 650)))
    assert found.umstiege == 1


def test_a_feeder_and_the_two_pieces_beat_a_later_arrival_with_one_change():
    # K -> E: the ICE, then the RE 11 through N arrives at 10:50 with one change, the RB at 11:30
    ice = Leg(60, "ICE", "K", 516, "G", 536)
    found = split("K", 510, 520, weiter={61: 62})
    assert found == [Connection(legs=(ice, PIECE1, PIECE2))]
    assert found[0].umstiege == 1
    # without the link the RE 11 needs two changes (with a slack of 1) and the RB wins
    rb = Leg(64, "RB 4", "G", 550, "E", 690)
    assert split("K", 510, 520, umstieg_min=1) == [Connection(legs=(ice, rb))]


THROUGH_V_TO_Z = [
    Connection(
        legs=(Leg(70, "RE 11", "V", 480, "L", 540), Leg(71, "RE 11", "L", 541, "Z", 600, True))
    )
]


def test_no_feeder_changes_onto_the_next_piece_of_a_train_that_left_the_start():
    # RE 11 runs V 08:00 -> L 09:00, then on as a new trip L 09:01 -> Q -> Z 10:00; the ICE
    # leaves V at 08:10 for Q. Changing from the ICE onto the second piece at Q would pass V
    # seated, and as the later departure it would replace the direct row
    trains = [
        (70, "RE 11", [("V", None, 480), ("L", 540, None)]),
        (71, "RE 11", [("L", None, 541), ("Q", 570, 570), ("Z", 600, None)]),
        (72, "ICE", [("V", None, 490), ("Q", 540, None)]),
    ]
    found = split("V", 470, 520, trains=trains, nach="Z", weiter={70: 71})
    assert found == THROUGH_V_TO_Z


def test_bezug_an_no_change_off_a_train_whose_next_piece_reaches_the_destination():
    # RE 11 runs V 08:00 -> Q 08:30 -> L 09:00, then on as a new trip to Z at 10:00; the ICE
    # leaves Q at 08:40 for Z 09:55. Changing off the first piece at Q would leave a train that
    # reaches Z itself, and as the earlier arrival it would replace the direct row
    trains = [
        (70, "RE 11", [("V", None, 480), ("Q", 510, 510), ("L", 540, None)]),
        (71, "RE 11", [("L", None, 541), ("Z", 600, None)]),
        (72, "ICE", [("Q", None, 520), ("Z", 595, None)]),
    ]
    found = split("V", 590, 610, trains=trains, nach="Z", weiter={70: 71}, bezug="an")
    assert found == THROUGH_V_TO_Z
