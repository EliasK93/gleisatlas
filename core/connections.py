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
    are those of `plan_fahrten`. `durch`: the leg continues the previous one in the same train
    (the feed cut the train into two trips there), so it is no change."""

    fahrt: int
    linie: str
    ab_eva: str
    ab: int
    an_eva: str
    an: int
    durch: bool = False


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
        return sum(not g.durch for g in self.legs) - 1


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

    `fahrten` is `plan_fahrten` (fahrt, linie, kategorie, tage, and optionally weiter), `halte` is
    `plan_halte` (fahrt, eva, gruppe, an, ab), ordered by fahrt and planned time. Times are
    minutes since the date's midnight. A transfer needs the next departure at least `umstieg_min`
    after the arrival and at most `MAX_WARTEN_MIN` after it, and may change to any EVA of the same
    `gruppe`. Only trains whose kategorie is in `kategorien` are used when it is given.

    `weiter` is the fahrt that continues a trip in the same train (the feed cut it in two); a
    frame without the column has no links. Staying on into it is no transfer and needs no
    `umstieg_min`: the row gets a leg per trip, the later one `durch`, and every count of
    transfers below leaves `durch` legs out.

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
    links: dict[int, int] = {}
    if "weiter" in fahrten.columns:
        linked = fahrten.filter(pl.col("weiter").is_not_null())
        links = dict(zip(linked["fahrt"].to_list(), linked["weiter"].to_list(), strict=True))
    args = (fahrten, halte, datum, von, nach, start, ende, bezug, umstieg_min, max_umstiege)
    return _scan(*args, kategorien, links, KURZ_DAUER_MIN) or _scan(
        *args, kategorien, links, MAX_DAUER_MIN
    )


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
    links: dict[int, int],
    max_dauer: int,
) -> list[Connection]:
    """`find_connections` over the connections within `max_dauer` minutes after the window
    (`bezug="ab"`) or before it (`bezug="an"`); `links` maps a fahrt to the one continuing it."""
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
        links = {b: a for a, b in links.items()}  # the reversed day rides from B back into A
    hops = hops.with_columns(
        origin=pl.col("ab_eva").is_in(list(firsts)) & pl.col("ab").is_between(start, ende),
        target=pl.col("an_eva").is_in(list(lasts)),
    ).sort(["ab", "fahrt", "seq"], descending=[True, False, True])
    # per trip: its first departure from a start EVA in scan time; the trips continuing it in the
    # same train take it over, since that train left the start too
    starts = hops.filter(pl.col("ab_eva").is_in(list(firsts))).group_by("fahrt").agg(pl.min("ab"))
    called: dict[int, int] = dict(zip(starts["fahrt"], starts["ab"], strict=True))
    for a, c in list(called.items()):
        b = links.get(a)
        while b is not None and c < called.get(b, _NEVER):
            called[b] = c
            b = links.get(b)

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
    # per trip: the hop whose `value` and `plan` hold the arrival and how when seated in it
    seated: dict[int, int] = {}
    # per group: departures (negated, ascending) and the best arrival and board hop of everything
    # leaving the group at that time or later
    profile: dict[str, tuple[list[int], list[list[int]], list[list[int]]]] = {}
    # per group: every departure (negated, ascending) and its hop, for when the best of the
    # profile leaves more than MAX_WARTEN_MIN after the arrival
    leaving: dict[str, tuple[list[int], list[int]]] = {}
    value: dict[int, list[int]] = {}  # per hop someone may board: its best arrival per j
    # per such hop, how its journey goes on per j: the exit hop, the next board hop or -1, and
    # whether that is staying on into the linked trip (same j) rather than a transfer (j - 1)
    plan: dict[int, list[tuple[int, int, bool]]] = {}
    candidates: list[int] = []

    for i in range(len(trip)):
        if is_target[i]:
            best = [arr[i]] * width
            how = [(i, -1, False)] * width
        elif arr_group[i] in ends:
            seated.pop(trip[i], None)  # never change in, nor sit through, the start or the end
            continue
        else:
            s = seated.get(trip[i])
            best, how = (
                (value[s][:], plan[s][:])
                if s is not None
                else ([_NEVER] * width, [(-1, -1, False)] * width)
            )
            # the linked trip's first hop leaves this hop's last stop a little later, so it came
            # first in the scan; the link rule lets no other stop of either trip share that group
            s = seated.get(links.get(trip[i], -1))
            if s is not None and dep_group[s] == arr_group[i] and dep[s] >= arr[i]:
                for j in range(width):
                    if value[s][j] < best[j]:
                        best[j] = value[s][j]
                        how[j] = (i, s, True)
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
                        how[j] = (i, b, False)
            if best[-1] == _NEVER:
                continue
        seated[trip[i]] = i
        value[i] = best
        plan[i] = how
        if is_origin[i]:
            candidates.append(i)
        if (c := called.get(trip[i])) is not None and c < dep[i]:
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
        durch = False
        while True:
            out, after, through = plan[i][j]
            g = Leg(trip[i], linie[trip[i]], dep_eva[i], dep[i], arr_eva[out], arr[out], durch)
            legs.append(g)
            if after < 0:
                return tuple(legs)
            i, j, durch = after, j if through else j - 1, through

    # the three steps of the docstring, in scan time (for `an` the reversed day); step 1 compares
    # the boardings of one train, which differ only when it calls at start EVAs of two groups;
    # j counts transfers without the stays on board into a linked trip, like `umstiege`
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
        # in travel order a leg is `durch` when the leg after it was in the reversed day
        kept = [
            tuple(
                Leg(g.fahrt, g.linie, g.an_eva, -g.an, g.ab_eva, -g.ab, d)
                for g, d in zip(legs[::-1], [False, *(h.durch for h in legs[:0:-1])], strict=True)
            )
            for legs in kept
        ]
    return sorted(
        (Connection(legs) for legs in kept),
        key=lambda c: (c.ab, c.an, c.umstiege, tuple(g.fahrt for g in c.legs)),
    )
