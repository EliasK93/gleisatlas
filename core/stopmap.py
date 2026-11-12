"""Mapping the stops of a timetable feed to our stations (EVAs), and the station groups that follow
from the feed's parent stations and from stations of one name side by side. The feeds carry no
EVA, so a stop finds its station by name and position."""

# pyright: reportUnknownMemberType=false
# (Polars' expression stubs are partially unknown under strict mode.)
import math
from collections.abc import Iterable, Sequence

import polars as pl

from core.search import norm

# A stop goes to the nearest station of the same normalised name within this distance, else to the
# nearest station within the second one.
NAME_RADIUS_M = 3_000
NEAR_RADIUS_M = 150
# Two stations of one name this close are one station with two EVAs (an S-Bahn EVA next to the
# main one, as at Berlin Hbf or Frankfurt Hbf).
SIBLING_RADIUS_M = 700
_EARTH_M = 6_371_000
# Grid cell in degrees for the near rule: wider than NEAR_RADIUS_M everywhere in Germany, so the
# nine cells around a stop hold every station within reach.
_CELL = 0.01


def _meters(lat_a: str, lon_a: str, lat_b: str, lon_b: str) -> pl.Expr:
    """The great-circle distance between two coordinate column pairs (haversine)."""
    rad = math.pi / 180
    d_lat = (pl.col(lat_b) - pl.col(lat_a)) * rad
    d_lon = (pl.col(lon_b) - pl.col(lon_a)) * rad
    h = (d_lat / 2).sin() ** 2 + (pl.col(lat_a) * rad).cos() * (pl.col(lat_b) * rad).cos() * (
        d_lon / 2
    ).sin() ** 2
    return 2 * _EARTH_M * h.sqrt().arcsin()


def _keys(names: pl.Series) -> pl.Series:
    """`norm` of each name; null for a missing or empty one."""
    return pl.Series([(norm(n) or None) if n else None for n in names], dtype=pl.String)


def _nearest(pairs: pl.DataFrame, radius: float) -> pl.DataFrame:
    """(stop_id, eva) of the nearest station per stop among `pairs` (stop_id, eva, distance)
    within `radius`; equally near stations go to the smaller EVA."""
    return (
        pairs.filter(pl.col("meters") <= radius)
        .sort("stop_id", "meters", "eva")
        .unique("stop_id", keep="first", maintain_order=True)
        .select("stop_id", "eva")
    )


def _by_name(stops: pl.DataFrame, stations: pl.DataFrame) -> pl.DataFrame:
    """The name rule: `stops` has stop_id, stop_lat, stop_lon, and key and parent_key (the
    normalised names of the stop and of its parent); `stations` has eva, lat, lon and key."""
    keys = pl.concat(
        [
            stops.select("stop_id", "stop_lat", "stop_lon", key=pl.col(c)).drop_nulls("key")
            for c in ("key", "parent_key")
        ]
    ).unique()
    pairs = keys.join(stations, on="key").with_columns(
        meters=_meters("stop_lat", "stop_lon", "lat", "lon")
    )
    return _nearest(pairs, NAME_RADIUS_M)


def _by_position(stops: pl.DataFrame, stations: pl.DataFrame) -> pl.DataFrame:
    """The near rule, over a grid so that the stops are not compared with every station."""
    offsets = pl.DataFrame({"d": [-1, 0, 1]})
    cells = (
        stops.with_columns(
            row=(pl.col("stop_lat") / _CELL).floor().cast(pl.Int64),
            col=(pl.col("stop_lon") / _CELL).floor().cast(pl.Int64),
        )
        .join(offsets.rename({"d": "d_row"}), how="cross")
        .join(offsets.rename({"d": "d_col"}), how="cross")
        .with_columns(row=pl.col("row") + pl.col("d_row"), col=pl.col("col") + pl.col("d_col"))
        .select("stop_id", "stop_lat", "stop_lon", "row", "col")
    )
    grid = stations.with_columns(
        row=(pl.col("lat") / _CELL).floor().cast(pl.Int64),
        col=(pl.col("lon") / _CELL).floor().cast(pl.Int64),
    )
    pairs = cells.join(grid, on=["row", "col"]).with_columns(
        meters=_meters("stop_lat", "stop_lon", "lat", "lon")
    )
    return _nearest(pairs, NEAR_RADIUS_M)


def _components(sets: Iterable[Sequence[str]]) -> dict[str, str]:
    """For each EVA of `sets` the smallest EVA of the set of EVAs that are linked through shared
    sets (union-find; the root of a set is always its smallest EVA)."""
    parent: dict[str, str] = {}

    def find(eva: str) -> str:
        root = parent.setdefault(eva, eva)
        while parent[root] != root:
            root = parent[root]
        parent[eva] = root
        return root

    for members in sets:
        roots = {find(eva) for eva in members}
        low = min(roots)
        for root in roots:
            parent[root] = low
    return {eva: find(eva) for eva in list(parent)}  # a root is the smallest EVA of its set


def station_groups(stations: pl.DataFrame, links: pl.DataFrame) -> pl.DataFrame:
    """(eva, gruppe) for every EVA of `stations` (eva, name, lat, lon) and of `links` (link, eva),
    sorted by eva. The EVAs that share a link (a parent station of a feed) are one group, and so
    are two stations of the same normalised name within SIBLING_RADIUS_M. Groups that share an
    EVA are one (a chain of them too): `gruppe` is the smallest EVA of such a connected set. A
    station without a name or a position is linked by name to none."""
    located = stations.filter(pl.col("lat").is_not_null() & pl.col("lon").is_not_null())
    named = (
        located.with_columns(key=_keys(located["name"]))
        .drop_nulls("key")
        .select("eva", "key", "lat", "lon")
    )
    siblings = named.join(named, on="key", suffix="_b").filter(
        (pl.col("eva") < pl.col("eva_b"))
        & (_meters("lat", "lon", "lat_b", "lon_b") <= SIBLING_RADIUS_M)
    )
    smallest = _components(
        [
            *links.group_by("link").agg(pl.col("eva"))["eva"].to_list(),
            *siblings.select("eva", "eva_b").rows(),
            *([eva] for eva in stations["eva"]),
        ]
    )
    return pl.DataFrame(
        {"eva": list(smallest), "gruppe": list(smallest.values())},
        schema={"eva": pl.String, "gruppe": pl.String},
    ).sort("eva")


def map_stops(stops: pl.DataFrame, stations: pl.DataFrame) -> pl.DataFrame:
    """The stops that map to a station, as (stop_id, eva, gruppe) sorted by stop_id; the others
    are left out. `stops` has stop_id, stop_name, stop_lat, stop_lon and parent_station (all
    String but the coordinates, which are Float64; the parent is null for a stop without one);
    `stations` has eva, name, lat and lon. A station without coordinates is never mapped to, a
    stop without coordinates never maps.

    A stop goes to the nearest station within NAME_RADIUS_M whose normalised name equals that of
    the stop or of its parent, else to the nearest station within NEAR_RADIUS_M.

    `gruppe` is that of `station_groups`, with the EVAs mapped from the stops that share a parent
    station (the stop itself when it has none) linked."""
    located = stations.filter(pl.col("lat").is_not_null() & pl.col("lon").is_not_null())
    named = located.with_columns(key=_keys(located["name"])).drop_nulls("key")
    parents = stops.select(parent_station=pl.col("stop_id"), parent_name=pl.col("stop_name"))
    here = stops.filter(pl.col("stop_lat").is_not_null() & pl.col("stop_lon").is_not_null()).join(
        parents, on="parent_station", how="left"
    )
    here = here.with_columns(key=_keys(here["stop_name"]), parent_key=_keys(here["parent_name"]))
    by_name = _by_name(here, named)
    by_position = _by_position(
        here.join(by_name, on="stop_id", how="anti"), located.select("eva", "lat", "lon")
    )
    mapped = pl.concat([by_name, by_position])

    links = mapped.join(
        stops.select("stop_id", link=pl.coalesce("parent_station", "stop_id")), on="stop_id"
    ).select("link", "eva")
    return mapped.join(station_groups(stations, links), on="eva").sort("stop_id")
