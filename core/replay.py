"""The replay of a connection over past days: which past train is a leg, which days count, and the
arrival, cancellation and transfer statistics from the actual times of those days."""

# pyright: reportUnknownMemberType=false
# (Polars' join, filter and group_by stubs are partially unknown under strict mode.)
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from math import prod
from typing import Literal

import polars as pl

from core.categories import category_expr
from core.connections import MAX_WARTEN_MIN, Connection, Leg
from core.holidays import nationwide_holidays
from core.search import norm
from core.stats import PUNCTUAL_BELOW_MIN, quantile

MIN_N = 15  # below this many days the sample is thin and the legs are combined as independent
_FAILED = 1 << 30  # sorts above every arrival

DayType = Literal["werktag", "samstag", "sonntag"]


@dataclass(frozen=True)
class TransferStats:
    """One transfer of a connection. `risk` is the share of the days that reached the transfer on
    which it was missed; p80, p90 and p95 are the planned transfer times in minutes that would
    have sufficed: (feeder arrival delay - next departure delay) + slack, from the days on which
    the planned pair of trains met (no fallback before it)."""

    risk: float | None
    p80: float | None
    p90: float | None
    p95: float | None


@dataclass(frozen=True)
class ReplayStats:
    """A connection over the past days of the date's day type. Arrivals are minutes since the
    chosen date's midnight; a failed day (cancelled, or a missed transfer without a fallback)
    sorts above every arrival, and a quantile on one is None. The shares are of n, with a failed
    day as late and as missing the deadline. With `unabhaengig` the legs' own days are combined as
    if independent and n is the smallest leg sample."""

    n: int
    wenig_daten: bool
    unabhaengig: bool
    first_day: date | None
    last_day: date | None
    median: float | None
    p90: float | None
    cancellation_risk: float | None
    punctual_share: float | None
    deadline_share: float | None  # None without a deadline
    transfers: tuple[TransferStats, ...]
    # per leg, the (day, trip) pairs it matched on every day it ran: equal for two connections that
    # are the same trains in the data; not part of the comparison of two statistics
    trips: tuple[tuple[tuple[date, str], ...], ...] = field(default=(), compare=False)
    # the actual arrivals as (minute, share of n) by minute: they sum to 1 minus the failed and
    # the cancelled share; not part of the comparison, like `trips`
    arrivals: tuple[tuple[int, float], ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class StationTransfer:
    """The arrival delays at a station in minutes, cancelled stops left out: the transfer time
    that would have sufficed in 80, 90 and 95 % of the arrivals."""

    n: int
    p80: float | None
    p90: float | None
    p95: float | None


def day_type(day: date) -> DayType:
    """Monday to Friday, Saturday, or Sunday and nationwide holiday."""
    if day.weekday() == 6 or day in nationwide_holidays(day.year):
        return "sonntag"
    return "samstag" if day.weekday() == 5 else "werktag"


def sample_days(datum: date, days: Iterable[date]) -> list[date]:
    """The `days` before `datum` of its day type, sorted."""
    kind = day_type(datum)
    return sorted({d for d in days if d < datum and day_type(d) == kind})


def _in_groups(frame: pl.DataFrame, column: str, gruppen: pl.DataFrame) -> pl.DataFrame:
    """`frame` with each EVA in `column` replaced by its group in `gruppen` (eva, gruppe); an EVA
    missing from it is its own group."""
    return (
        frame.join(gruppen.select(pl.col("eva").alias(column), "gruppe"), on=column, how="left")
        .with_columns(pl.coalesce("gruppe", column).alias(column))
        .drop("gruppe")
    )


def match_legs(legs: pl.DataFrame, rows: pl.DataFrame, gruppen: pl.DataFrame) -> pl.DataFrame:
    """The past trip of each leg per day as (key, day, trip), sorted by key and day.

    `legs` has (key, ab_eva, ab, an_eva, an) and optionally linie; `rows` is the replay table
    (eva, day, trip, ab_plan, an_plan, and linie when the legs have one); `gruppen` is the station
    group table (eva, gruppe). A trip matches when it has a stop in the group of ab_eva with
    ab_plan == ab and one in the group of an_eva with an_plan == an; the alight stop is later by
    plan since an > ab. A leg that found a train of its own type (the leading letters of the
    linie by `core.search.norm`: "ICE" is not "IC") on at least one day takes only such trains: on
    a day without one it did not run. A leg whose type never occurs (a renamed service) takes any.
    Of several candidates on a day (coupled trains, or two trains in the feed that share a path)
    the one of the leg's type wins, then the one whose linie starts with the leg's, then the lower
    trip.
    shortcut: a GTFS trip that starts after midnight but is encoded as 24:10 on the day before
    never matches, since our trip counts from its own start day (00:10 of the next day); revisit
    when night trips show no history."""
    by_line = "linie" in legs.columns
    columns = ["eva", "day", "trip", "ab_plan", "an_plan", *(["linie"] if by_line else [])]
    trips = _in_groups(rows.select(columns), "eva", gruppen)
    legs = _in_groups(_in_groups(legs, "ab_eva", gruppen), "an_eva", gruppen)
    return _match(legs, trips)


def _match(legs: pl.DataFrame, trips: pl.DataFrame) -> pl.DataFrame:
    """`match_legs` on legs and rows whose EVAs are already station groups."""
    board = trips.join(
        legs.select("key", eva="ab_eva", ab_plan=pl.col("ab").cast(pl.Int16)),
        on=["eva", "ab_plan"],
    )
    alight = trips.join(
        legs.select("key", eva="an_eva", an_plan=pl.col("an").cast(pl.Int16)),
        on=["eva", "an_plan"],
    )
    found = board.join(alight.select("key", "day", "trip"), on=["key", "day", "trip"])
    if "linie" in legs.columns:
        normed = {c: pl.col(c).map_elements(norm, return_dtype=pl.String) for c in ("linie", "leg")}
        kind = {c: normed[c].str.extract(r"^(\p{L}*)", 1) for c in normed}
        found = found.join(legs.select("key", leg="linie"), on="key").with_columns(
            other_type=kind["linie"] != kind["leg"],
            other=~normed["linie"].str.starts_with(normed["leg"]),
        )
    else:
        found = found.with_columns(other_type=pl.lit(False), other=pl.lit(False))
    found = found.filter(~pl.col("other_type") | pl.col("other_type").all().over("key"))
    return (
        found.sort("key", "day", "other_type", "other", "trip")
        .group_by("key", "day", maintain_order=True)
        .agg(pl.col("trip").first())
        .sort("key", "day")
    )


@dataclass
class _Tally:
    """Weighted outcomes: one per day in the replay, one per combination under independence."""

    arrivals: Counter[int]
    failed: int  # missed transfers without a fallback
    cancelled: int
    tried: list[int]  # per transfer: reached it
    missed: list[int]  # per transfer
    needed: list[Counter[int]]  # per transfer: the transfer time that would have sufficed


def _new_tally(transfers: int) -> _Tally:
    return _Tally(
        Counter(), 0, 0, [0] * transfers, [0] * transfers, [Counter() for _ in range(transfers)]
    )


def _q(counts: Counter[int], q: float) -> float | None:
    """`core.stats.quantile` of weighted values; None when empty or when it lands on a failure."""
    if not counts:
        return None
    value = quantile(sorted(counts.items()), q)
    return None if value >= _FAILED else value


def _stats(
    tally: _Tally,
    connection: Connection,
    n: int,
    days: list[date],
    frist: int | None,
    min_n: int,
    unabhaengig: bool,
) -> ReplayStats:
    total = sum(tally.arrivals.values()) + tally.failed + tally.cancelled
    sorted_all = tally.arrivals + Counter({_FAILED: tally.failed + tally.cancelled})

    def share(ok: int) -> float | None:
        return ok / total if total else None

    late = connection.an + PUNCTUAL_BELOW_MIN
    return ReplayStats(
        n=n,
        wenig_daten=n < min_n or unabhaengig,  # the legs were combined because few days were joint
        unabhaengig=unabhaengig,
        first_day=min(days) if days else None,
        last_day=max(days) if days else None,
        median=_q(sorted_all, 0.5),
        p90=_q(sorted_all, 0.9),
        cancellation_risk=share(tally.cancelled),
        punctual_share=share(sum(w for a, w in tally.arrivals.items() if a < late)),
        deadline_share=None
        if frist is None
        else share(sum(w for a, w in tally.arrivals.items() if a <= frist)),
        arrivals=tuple((a, w / total) for a, w in sorted(tally.arrivals.items())),
        transfers=tuple(
            TransferStats(
                risk=missed / tried if tried else None,
                p80=_q(needed, 0.8),
                p90=_q(needed, 0.9),
                p95=_q(needed, 0.95),
            )
            for tried, missed, needed in zip(tally.tried, tally.missed, tally.needed, strict=True)
        ),
    )


@dataclass(frozen=True)
class _Stop:
    plan: int
    actual: int
    cancelled: bool


class _Day:
    """The stops of one day's rows, looked up by trip or by line. `replay` hands it rows and legs
    whose EVAs are station groups."""

    def __init__(self) -> None:
        self.dep: dict[tuple[str, str, int], _Stop] = {}  # (trip, eva, ab_plan)
        self.arr: dict[tuple[str, str, int], _Stop] = {}  # (trip, eva, an_plan)
        self.line_deps: dict[tuple[str, str], list[tuple[str, _Stop]]] = {}  # (linie, eva)
        self.trip_arrs: dict[tuple[str, str], list[_Stop]] = {}  # (trip, eva)
        self.linie: dict[str, str] = {}

    def add(self, row: dict[str, object]) -> None:
        trip, eva, linie = str(row["trip"]), str(row["eva"]), str(row["linie"])
        self.linie[trip] = linie
        ab, an = row["ab_plan"], row["an_plan"]
        if isinstance(ab, int):
            stop = _stop(ab, row["ab_delay"], row["departure_is_canceled"])
            self.dep[trip, eva, ab] = stop
            self.line_deps.setdefault((linie, eva), []).append((trip, stop))
        if isinstance(an, int):
            stop = _stop(an, row["an_delay"], row["arrival_is_canceled"])
            self.arr[trip, eva, an] = stop
            self.trip_arrs.setdefault((trip, eva), []).append(stop)

    def ride(self, trip: str, leg: Leg) -> tuple[_Stop, _Stop]:
        """The board and alight stop of a leg's matched trip."""
        return self.dep[trip, leg.ab_eva, leg.ab], self.arr[trip, leg.an_eva, leg.an]

    def fallback(self, linie: str, missed: Leg, ready: int) -> _Stop | None:
        """The arrival at the leg's alight EVA of the train of `linie` that leaves the leg's board
        EVA first in fact at `ready` or later, by plan after the missed one and at most
        MAX_WARTEN_MIN later, not cancelled at either stop. Ties: the earlier plan, then trip."""
        options: list[tuple[int, int, str, _Stop]] = []
        for trip, dep in self.line_deps.get((linie, missed.ab_eva), []):
            if dep.cancelled or dep.actual < ready:
                continue
            if not missed.ab < dep.plan <= missed.ab + MAX_WARTEN_MIN:
                continue
            arrivals = self.trip_arrs.get((trip, missed.an_eva), [])
            alight = min(
                (s for s in arrivals if s.plan > dep.plan), key=lambda s: s.plan, default=None
            )
            if alight is not None and not alight.cancelled:
                options.append((dep.actual, dep.plan, trip, alight))
        return min(options, key=lambda o: o[:3])[3] if options else None


def _stop(plan: int, delay: object, cancelled: object) -> _Stop:
    """A stop's times; a missing delay is on time."""
    return _Stop(plan, plan + (delay if isinstance(delay, int) else 0), cancelled is True)


def _replay_days(
    connection: Connection, matched: list[dict[date, str]], days: dict[date, _Day], slack: int
) -> tuple[_Tally, list[date]]:
    """Each day on which every leg found its train, played with that day's actual times."""
    legs = connection.legs
    tally = _new_tally(len(legs) - 1)
    counted: list[date] = []
    for day, stops in days.items():
        trips = [m[day] for m in matched if day in m]
        if len(trips) < len(legs):
            continue
        counted.append(day)
        rides = [stops.ride(t, leg) for t, leg in zip(trips, legs, strict=True)]
        if any(board.cancelled or alight.cancelled for board, alight in rides):
            tally.cancelled += 1
            continue
        reached: int | None = rides[0][1].actual
        on_plan = True  # every earlier transfer was made with the planned trains
        for i, leg in enumerate(legs[1:]):
            if reached is None:
                break
            board, alight = rides[i + 1]
            gap = 0 if leg.durch else slack  # staying on board needs no slack
            tally.tried[i] += 1
            if on_plan:
                tally.needed[i][(reached - legs[i].an) - (board.actual - leg.ab) + gap] += 1
            if reached + gap <= board.actual:
                reached = alight.actual
                continue
            tally.missed[i] += 1
            on_plan = False
            saved = stops.fallback(stops.linie[trips[i + 1]], leg, reached + gap)
            reached = saved.actual if saved else None
        if reached is None:
            tally.failed += 1
        else:
            tally.arrivals[reached] += 1
    return tally, counted


def _independent(
    connection: Connection, matched: list[dict[date, str]], days: dict[date, _Day], slack: int
) -> tuple[_Tally, int, list[date]]:
    """Every combination of the legs' own days, each with weight 1, folded leg by leg; n is the
    smallest leg sample.
    shortcut: a missed transfer fails the combination, without the same-line fallback of the
    replay, since the fallback train's times belong to one day; revisit if thin samples should
    get the fallback too."""
    legs = connection.legs
    tally = _new_tally(len(legs) - 1)
    outcomes: list[Counter[tuple[int, int] | None]] = []  # (departure, arrival); None: cancelled
    for leg, trips in zip(legs, matched, strict=True):
        seen: Counter[tuple[int, int] | None] = Counter()
        for day, trip in trips.items():
            board, alight = days[day].ride(trip, leg)
            cancelled = board.cancelled or alight.cancelled
            seen[None if cancelled else (board.actual, alight.actual)] += 1
        outcomes.append(seen)
    n = min(sum(o.values()) for o in outcomes)
    used = sorted({d for m in matched for d in m})
    if n == 0:
        return tally, 0, used

    # A combination with any cancelled leg is a cancellation before any transfer counts, so the
    # fold runs over the runs that were not cancelled and a transfer's weight carries the later
    # legs' runs that were not cancelled either.
    ran = [[(o, w) for o, w in out.items() if o is not None] for out in outcomes]
    sizes = [sum(w for _, w in r) for r in ran]
    cancelled = prod(sum(o.values()) for o in outcomes) - prod(sizes)
    state: Counter[int] = Counter()  # arrivals after the legs so far
    for (_, arr), w in ran[0]:
        state[arr] += w
    failed = 0
    for i, leg in enumerate(legs[1:]):
        later = prod(sizes[i + 2 :])
        failed *= sizes[i + 1]
        gap = 0 if leg.durch else slack
        nxt: Counter[int] = Counter()
        for reached, w in state.items():
            for (dep, arr), v in ran[i + 1]:
                tally.tried[i] += w * v * later
                tally.needed[i][(reached - legs[i].an) - (dep - leg.ab) + gap] += w * v * later
                if leg.durch or reached + gap <= dep:  # one train, though two days are paired
                    nxt[arr] += w * v
                else:
                    tally.missed[i] += w * v * later
                    failed += w * v
        state = nxt
    tally.arrivals, tally.failed, tally.cancelled = state, failed, cancelled
    return tally, n, used


def replay(
    connections: Sequence[Connection],
    rows: pl.DataFrame,
    datum: date,
    gruppen: pl.DataFrame,
    *,
    umstieg_min: int = 5,
    frist: int | None = None,
    min_n: int = MIN_N,
) -> list[ReplayStats]:
    """The statistics of each connection over the days of `rows` before `datum` of its day type.

    `rows` is the replay table (linie, day, trip, eva, an_plan, an_delay, ab_plan, ab_delay,
    arrival_is_canceled, departure_is_canceled; plans in minutes since the trip day's midnight)
    at every EVA of the legs' station groups; `gruppen` is the group table (eva, gruppe). Stops
    are compared by station group, so a train found at a sibling EVA of a leg's station counts.
    A day on which a leg found no train is not counted. A cancelled board or alight stop fails
    the day as a cancellation. A transfer is missed when the feeder's actual arrival plus
    `umstieg_min` is after the next train's actual departure; then the first train of the next
    leg's line that leaves in time takes over (`_Day.fallback`), or the day fails. `frist` is a
    deadline in minutes since the date's midnight. With fewer than `min_n` days and a transfer the
    legs are combined as if independent. Each result carries `trips`, the past trips its legs
    matched."""
    if not connections:
        return []
    group = dict(gruppen.select("eva", "gruppe").iter_rows())
    connections = [
        Connection(
            tuple(
                replace(
                    leg,
                    ab_eva=group.get(leg.ab_eva, leg.ab_eva),
                    an_eva=group.get(leg.an_eva, leg.an_eva),
                )
                for leg in c.legs
            )
        )
        for c in connections
    ]
    days = sample_days(datum, rows["day"].unique().to_list())
    groups = {e for c in connections for leg in c.legs for e in (leg.ab_eva, leg.an_eva)}
    sub = _in_groups(rows.filter(pl.col("day").is_in(days)), "eva", gruppen).filter(
        pl.col("eva").is_in(list(groups))
    )
    legs = [leg for c in connections for leg in c.legs]
    table = pl.DataFrame(
        {
            "key": list(range(len(legs))),
            "ab_eva": [leg.ab_eva for leg in legs],
            "ab": [leg.ab for leg in legs],
            "an_eva": [leg.an_eva for leg in legs],
            "an": [leg.an for leg in legs],
            "linie": [leg.linie for leg in legs],
        }
    )
    found = _match(table, sub)  # legs and rows are mapped to their groups above
    matched: list[dict[date, str]] = [{} for _ in legs]
    for key, day, trip in found.iter_rows():
        matched[key][day] = trip
    # only the matched trips and the same-line trains a fallback may take are ever looked up
    trips = found["trip"].unique().implode()
    lines = sub.filter(pl.col("trip").is_in(trips))["linie"].unique().implode()
    sub = sub.filter(pl.col("trip").is_in(trips) | pl.col("linie").is_in(lines))
    by_day = {d: _Day() for d in days}
    for row in sub.iter_rows(named=True):
        by_day[row["day"]].add(row)

    out: list[ReplayStats] = []
    first = 0
    for connection in connections:
        mine = matched[first : first + len(connection.legs)]
        first += len(connection.legs)
        tally, counted = _replay_days(connection, mine, by_day, umstieg_min)
        if len(counted) < min_n and connection.umstiege > 0:
            tally, n, used = _independent(connection, mine, by_day, umstieg_min)
            stats = _stats(tally, connection, n, used, frist, min_n, True)
        else:
            stats = _stats(tally, connection, len(counted), counted, frist, min_n, False)
        out.append(replace(stats, trips=tuple(tuple(m.items()) for m in mine)))
    return out


def umstiegszeit(
    rows: pl.DataFrame,
    eva: str,
    gruppen: pl.DataFrame,
    umstieg_min: int = 5,
    *,
    linie: str | None = None,
    kategorie: str | None = None,
) -> StationTransfer:
    """The P80, P90 and P95 of the arrival delays at every EVA of the station group of `eva` in
    `rows` (the replay table) plus `umstieg_min`, as in `TransferStats` with a next train on time;
    cancelled stops left out and a missing delay as 0. `gruppen` is the group table (eva,
    gruppe). `linie` keeps the arrivals of that line id only, `kategorie` those of lines of that
    category by the leading letters of the line name (as the plan tables derive it)."""
    here = _in_groups(pl.DataFrame({"eva": [eva]}), "eva", gruppen).item()
    keep = (
        pl.col("an_plan").is_not_null()
        & ~pl.col("arrival_is_canceled")
        & (pl.lit(True) if linie is None else pl.col("linie") == linie)
    )
    if kategorie is not None:
        letters = pl.col("linie").str.extract(r"^[A-Za-z]+", 0).fill_null("")
        keep &= category_expr(letters) == kategorie
    counts = (
        _in_groups(rows, "eva", gruppen)
        .filter((pl.col("eva") == here) & keep)
        .select(delay=pl.col("an_delay").fill_null(0) + umstieg_min)
        .group_by("delay")
        .len()
        .sort("delay")
    )
    buckets: list[tuple[int, int]] = list(counts.iter_rows())
    if not buckets:
        return StationTransfer(n=0, p80=None, p90=None, p95=None)
    return StationTransfer(
        n=sum(c for _, c in buckets),
        p80=quantile(buckets, 0.8),
        p90=quantile(buckets, 0.9),
        p95=quantile(buckets, 0.95),
    )
