"""The connection search on the trains of one date: a row for every train of a time window, with
a transfer slack and a limit on the number of transfers."""

# pyright: reportUnknownMemberType=false
# (Polars' filter, sort and with_columns stubs are partially unknown under strict mode.)
from bisect import bisect_left, bisect_right
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from typing import Literal

import polars as pl

# the longest planned wait for a transfer; the replay's same-line fallback has the same cap
MAX_WARTEN_MIN = 120
# a row drops when another departs no earlier and arrives at least this much earlier
DOMINANZ_MIN = 60
KURZ_DAUER_MIN = 360  # the search looks this far past the window first
MAX_DAUER_MIN = 720  # and this far when the first look finds no connection
_NEVER = 1 << 30  # an arrival that is not reachable


@dataclass(frozen=True)
class Leg:
    """One train of a connection: board at `ab_eva` at the planned `ab`, alight at `an_eva` at the
    planned `an`, both in minutes since the date's midnight (may exceed 1440). `fahrt` and `linie`
    are those of `plan_fahrten`."""

    fahrt: int
    linie: str
    ab_eva: str
    ab: int
    an_eva: str
    an: int


@dataclass(frozen=True)
class Connection:
    legs: tuple[Leg, ...]

    @property
    def ab(self) -> int:
        return self.legs[0].ab

    @property
    def an(self) -> int:
        return self.legs[-1].an

    @property
    def umstiege(self) -> int:
        return len(self.legs) - 1


def _hops(
    fahrten: pl.DataFrame, halte: pl.DataFrame, datum: date, kategorien: Collection[str] | None
) -> pl.DataFrame:
    """The elementary connections of the trips that run on `datum`: one row per pair of
    consecutive stops of a trip, with (fahrt, seq, ab_eva, ab_gruppe, ab, an_eva, an_gruppe, an);
    seq is the stop's place in `halte`. A pair needs a departure at the first and an arrival at
    the second stop.
    shortcut: only trips of `datum` itself, so a late-evening journey that needs a trip of the
    next service day (00:10 on the next date, minute 1450 of this one) is not found; revisit when
    the planner offers connections across midnight."""
    runs = fahrten.filter(pl.col("tage").list.contains(datum))
    if kategorien is not None:
        runs = runs.filter(pl.col("kategorie").is_in(list(kategorien)))
    stops = halte.with_row_index("seq").filter(pl.col("fahrt").is_in(runs["fahrt"].implode()))
    after = {c: pl.col(c).shift(-1) for c in ("fahrt", "eva", "gruppe", "an")}
    return stops.select(
        "fahrt",
        "seq",
        ab_eva="eva",
        ab_gruppe="gruppe",
        ab=pl.col("ab").cast(pl.Int32),
        an_eva=after["eva"],
        an_gruppe=after["gruppe"],
        an=after["an"].cast(pl.Int32),
        same=after["fahrt"] == pl.col("fahrt"),
    ).filter(pl.col("same") & pl.col("ab").is_not_null() & pl.col("an").is_not_null())


def find_connections(
    fahrten: pl.DataFrame,
    halte: pl.DataFrame,
    datum: date,
    von: Collection[str],
    nach: Collection[str],
    start: int,
    ende: int,
    *,
    bezug: Literal["ab", "an"] = "ab",
    umstieg_min: int = 5,
    max_umstiege: int = 2,
    kategorien: Collection[str] | None = None,
) -> list[Connection]:
    """The connections from an EVA of `von` to an EVA of `nach` on `datum`, a row for every train
    of the window, sorted by departure, then arrival.

    `fahrten` is `plan_fahrten` (fahrt, linie, kategorie, tage), `halte` is `plan_halte` (fahrt,
    eva, gruppe, an, ab), ordered by fahrt and planned time. Times are minutes since the date's
    midnight. A transfer needs the next departure at least `umstieg_min` after the arrival and at
    most `MAX_WARTEN_MIN` after it, and may change to any EVA of the same `gruppe`. Only trains
    whose kategorie is in `kategorien` are used when it is given.

    No connection passes the start or the end on the way: it never changes in, nor sits through,
    the `gruppe` of a `von` or `nach` EVA. With `bezug="ab"` it never changes onto a train that
    left a `von` EVA earlier (at or after `start`), since that train is its own row.

    `bezug="ab"`, in three steps:
    1. for each train leaving `von` in [start, ende], the connection starting with it that has
       the fewest transfers, then arrives earliest, then boards latest;
    2. of the rows ending with the same train, the one departing latest, then with the fewest
       transfers, then arriving earliest, then the lower fahrt ids, so short feeders to one main
       train give one row;
    3. a row drops when another departs no earlier and arrives at least `DOMINANZ_MIN` earlier,
       so a slow train stays unless a later one is an hour faster.
    `bezug="an"` is the mirror image: per train arriving at `nach` in [start, ende] the fewest
    transfers, then the latest departure; of the rows starting with the same train the one
    arriving earliest; a row drops when another arrives no later and departs at least
    `DOMINANZ_MIN` later; and it never changes off a train that reaches a `nach` EVA later (at or
    before `ende`).

    The search is a profile connection scan (one pass over the elementary connections, latest
    first) with one arrival per number of transfers left. `bezug="an"` runs the same scan on the
    reversed day: minute t becomes -t and every hop runs backwards, so departing latest becomes
    arriving earliest.
    shortcut: only connections within `KURZ_DAUER_MIN` minutes after the window (`bezug="ab"`) or
    before it (`bezug="an"`) are scanned, and within `MAX_DAUER_MIN` only when that finds none,
    since the scan over the whole network is most of a request's time. A journey reaching further
    than `KURZ_DAUER_MIN` past the window is not found when another row of the window is, nor one
    beyond `MAX_DAUER_MIN` at all, and an answer without a row within `KURZ_DAUER_MIN` scans
    twice; revisit if the planner needs them or empty answers grow slow.
    """
    args = (fahrten, halte, datum, von, nach, start, ende, bezug, umstieg_min, max_umstiege)
    return _scan(*args, kategorien, KURZ_DAUER_MIN) or _scan(*args, kategorien, MAX_DAUER_MIN)


def _scan(
    fahrten: pl.DataFrame,
    halte: pl.DataFrame,
    datum: date,
    von: Collection[str],
    nach: Collection[str],
    start: int,
    ende: int,
    bezug: Literal["ab", "an"],
    umstieg_min: int,
    max_umstiege: int,
    kategorien: Collection[str] | None,
    max_dauer: int,
) -> list[Connection]:
    """`find_connections` over the connections within `max_dauer` minutes after the window
    (`bezug="ab"`) or before it (`bezug="an"`)."""
    hops = _hops(fahrten, halte, datum, kategorien)
    ends = set(halte.filter(pl.col("eva").is_in([*von, *nach]))["gruppe"].to_list())
    if bezug == "ab":
        hops = hops.filter((pl.col("ab") >= start) & (pl.col("an") <= ende + max_dauer))
        firsts, lasts = von, nach
    else:
        hops = hops.filter((pl.col("an") <= ende) & (pl.col("ab") >= start - max_dauer)).select(
            "fahrt",
            seq=-pl.col("seq").cast(pl.Int64),
            ab_eva="an_eva",
            ab_gruppe="an_gruppe",
            ab=-pl.col("an"),
            an_eva="ab_eva",
            an_gruppe="ab_gruppe",
            an=-pl.col("ab"),
        )
        firsts, lasts, start, ende = nach, von, -ende, -start
    hops = hops.with_columns(
        origin=pl.col("ab_eva").is_in(list(firsts)) & pl.col("ab").is_between(start, ende),
        target=pl.col("an_eva").is_in(list(lasts)),
        # the trip's first departure from a start EVA in scan time
        called=pl.when(pl.col("ab_eva").is_in(list(firsts))).then("ab").min().over("fahrt"),
    ).sort(["ab", "fahrt", "seq"], descending=[True, False, True])
    called: list[int | None] = hops["called"].to_list()

    trip: list[int] = hops["fahrt"].to_list()
    dep: list[int] = hops["ab"].to_list()
    arr: list[int] = hops["an"].to_list()
    dep_eva: list[str] = hops["ab_eva"].to_list()
    arr_eva: list[str] = hops["an_eva"].to_list()
    dep_group: list[str] = hops["ab_gruppe"].to_list()
    arr_group: list[str] = hops["an_gruppe"].to_list()
    is_origin: list[bool] = hops["origin"].to_list()
    is_target: list[bool] = hops["target"].to_list()

    width = max_umstiege + 1  # index j: at most j transfers from here
    # per trip: the arrival and how (exit hop, next board hop or -1) when seated in it
    seated: dict[int, tuple[list[int], list[tuple[int, int]]]] = {}
    # per group: departures (negated, ascending) and the best arrival and board hop of everything
    # leaving the group at that time or later
    profile: dict[str, tuple[list[int], list[list[int]], list[list[int]]]] = {}
    # per group: every departure (negated, ascending) and its hop, for when the best of the
    # profile leaves more than MAX_WARTEN_MIN after the arrival
    leaving: dict[str, tuple[list[int], list[int]]] = {}
    value: dict[int, list[int]] = {}  # per hop in `leaving`: its best arrival per j
    # for every hop someone may board: how its journey goes on, per j
    plan: dict[int, list[tuple[int, int]]] = {}
    candidates: list[int] = []

    for i in range(len(trip)):
        if is_target[i]:
            best = [arr[i]] * width
            how = [(i, -1)] * width
        elif arr_group[i] in ends:
            seated.pop(trip[i], None)  # never change in, nor sit through, the start or the end
            continue
        else:
            state = seated.get(trip[i])
            best, how = (
                (state[0][:], state[1][:]) if state else ([_NEVER] * width, [(-1, -1)] * width)
            )
            there = profile.get(arr_group[i])
            ready, limit = arr[i] + umstieg_min, arr[i] + MAX_WARTEN_MIN
            k = bisect_right(there[0], -ready) - 1 if there is not None else -1
            if there is not None and k >= 0:
                later, board = there[1][k], there[2][k]
                for j in range(1, width):
                    a, b = later[j - 1], board[j - 1]
                    if a < best[j] and dep[b] > limit:
                        negs, hops_out = leaving[arr_group[i]]
                        a, b = _NEVER, -1
                        for x in hops_out[bisect_left(negs, -limit) : bisect_right(negs, -ready)]:
                            if value[x][j - 1] < a:
                                a, b = value[x][j - 1], x
                    if a < best[j]:
                        best[j] = a
                        how[j] = (i, b)
            if best[-1] == _NEVER:
                continue
        seated[trip[i]] = (best, how)
        value[i] = best
        plan[i] = how
        if is_origin[i]:
            candidates.append(i)
        if (c := called[i]) is not None and c < dep[i]:
            continue  # the trip left a start EVA before, so nobody changes onto it

        negs, hops_out = leaving.setdefault(dep_group[i], ([], []))
        negs.append(-dep[i])
        hops_out.append(i)
        deps, arrs, boards = profile.setdefault(dep_group[i], ([], [], []))
        last, last_who = (arrs[-1], boards[-1]) if arrs else ([_NEVER] * width, [-1] * width)
        if any(b < a for b, a in zip(best, last, strict=True)):
            cum = [min(b, a) for b, a in zip(best, last, strict=True)]
            who = [i if best[j] < last[j] else last_who[j] for j in range(width)]
            if deps and deps[-1] == -dep[i]:
                arrs[-1], boards[-1] = cum, who
            else:
                deps.append(-dep[i])
                arrs.append(cum)
                boards.append(who)

    linie = dict(zip(fahrten["fahrt"].to_list(), fahrten["linie"].to_list(), strict=True))

    def legs_from(i: int, j: int) -> tuple[Leg, ...]:
        legs: list[Leg] = []
        while True:
            out, after = plan[i][j]
            legs.append(Leg(trip[i], linie[trip[i]], dep_eva[i], dep[i], arr_eva[out], arr[out]))
            if after < 0:
                return tuple(legs)
            i, j = after, j - 1

    # the three steps of the docstring, in scan time (for `an` the reversed day); step 1 compares
    # the boardings of one train, which differ only when it calls at start EVAs of two groups
    per_first: dict[int, tuple[tuple[int, int, int], tuple[Leg, ...]]] = {}
    for i in candidates:
        best = value[i]
        fewest = next(j for j, a in enumerate(best) if a < _NEVER)
        key = (fewest, best[fewest], -dep[i])
        if trip[i] not in per_first or key < per_first[trip[i]][0]:
            per_first[trip[i]] = (key, legs_from(i, fewest))
    per_last: dict[int, tuple[tuple[int, int, int, tuple[int, ...]], tuple[Leg, ...]]] = {}
    for (fewest, a, d), legs in per_first.values():
        key = (d, fewest, a, tuple(g.fahrt for g in legs))
        if legs[-1].fahrt not in per_last or key < per_last[legs[-1].fahrt][0]:
            per_last[legs[-1].fahrt] = (key, legs)
    rows = [legs for _, legs in per_last.values()]
    kept = [
        legs
        for legs in rows
        if not any(o[0].ab >= legs[0].ab and o[-1].an <= legs[-1].an - DOMINANZ_MIN for o in rows)
    ]

    if bezug == "an":
        kept = [
            tuple(Leg(g.fahrt, g.linie, g.an_eva, -g.an, g.ab_eva, -g.ab) for g in legs[::-1])
            for legs in kept
        ]
    return sorted(
        (Connection(legs) for legs in kept),
        key=lambda c: (c.ab, c.an, c.umstiege, tuple(g.fahrt for g in c.legs)),
    )
