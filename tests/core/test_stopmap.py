import polars as pl

from core.stopmap import map_stops, station_groups

# One degree of latitude is 111 km: 0.001 is 111 m, 0.002 is 222 m, 0.02 is 2.2 km, 0.03 is 3.3 km.
STATIONS = pl.DataFrame(
    {
        "eva": ["1", "2", "3", "4", "5", "6"],
        "name": ["Alpha Hbf", "Beta", "Alpha Hbf", "Gamma", "Delta", None],
        "lat": [50.0, 51.0, 50.0, 52.0, None, 53.0],
        "lon": [7.0, 8.0, 7.02, 9.0, None, 10.0],
    },
    schema={"eva": pl.String, "name": pl.String, "lat": pl.Float64, "lon": pl.Float64},
)


def stops(*rows: tuple[str, str, float | None, float | None, str | None]) -> pl.DataFrame:
    """Rows are (stop_id, stop_name, lat, lon, parent_station)."""
    return pl.DataFrame(
        rows,
        schema={
            "stop_id": pl.String,
            "stop_name": pl.String,
            "stop_lat": pl.Float64,
            "stop_lon": pl.Float64,
            "parent_station": pl.String,
        },
        orient="row",
    )


def evas(
    *rows: tuple[str, str, float | None, float | None, str | None],
    stations: pl.DataFrame = STATIONS,
) -> dict[str, str]:
    mapped = map_stops(stops(*rows), stations)
    return dict(zip(mapped["stop_id"], mapped["eva"], strict=True))


def test_the_result_holds_only_mapped_stops_sorted_by_stop_id():
    mapped = map_stops(
        stops(
            ("b", "Beta", 51.0, 8.0, None),
            ("x", "Nowhere", 0.0, 0.0, None),
            ("a", "Alpha Hbf", 50.0, 7.0, None),
        ),
        STATIONS,
    )
    assert mapped.schema == {"stop_id": pl.String, "eva": pl.String, "gruppe": pl.String}
    assert mapped.select("stop_id", "eva").rows() == [("a", "1"), ("b", "2")]


def test_the_name_ignores_case_spaces_and_hyphens():
    assert evas(("a", "beta", 51.0, 8.0, None), ("b", "ALPHA-Hbf", 50.0, 7.0, None)) == {
        "a": "2",
        "b": "1",
    }


def test_the_name_matches_the_nearest_station_of_that_name_within_3_km():
    near_second = ("a", "Alpha Hbf", 50.0, 7.019, None)  # 70 m from EVA 3, 1.4 km from EVA 1
    far = ("b", "Beta", 51.02, 8.0, None)  # 2.2 km from Beta
    too_far = ("c", "Beta", 51.03, 8.0, None)  # 3.3 km from Beta, nothing else near
    assert evas(near_second, far, too_far) == {"a": "3", "b": "2"}


def test_the_name_beats_a_nearer_station_of_another_name():
    quay_and_harbour = pl.DataFrame(
        {"eva": ["8", "9"], "name": ["Quay", "Harbour"], "lat": [50.0, 50.0], "lon": [7.0, 7.02]}
    )
    # 7 m from Quay, 1.4 km from Harbour
    assert evas(("a", "Harbour", 50.0, 7.0001, None), stations=quay_and_harbour) == {"a": "9"}


def test_a_stop_takes_the_name_of_its_parent_when_its_own_has_no_match():
    parent = ("p", "Beta", 51.0, 8.0, None)
    child = ("c", "Gleis 3", 51.01, 8.0, "p")  # 1.1 km from Beta, the parent's name matches
    assert evas(parent, child) == {"p": "2", "c": "2"}


def test_without_a_name_match_the_nearest_station_within_150_m_counts():
    close = ("a", "Somewhere", 52.001, 9.0, None)  # 111 m from Gamma
    not_close = ("b", "Elsewhere", 52.002, 9.0, None)  # 222 m from Gamma
    assert evas(close, not_close) == {"a": "4"}


def test_a_name_match_beyond_3_km_falls_back_to_the_position_rule():
    assert evas(("a", "Beta", 51.03, 8.0, None)) == {}  # 3.3 km from Beta, no other station near
    assert evas(("a", "Beta", 52.0, 9.0005, None)) == {
        "a": "4"
    }  # 100 km from Beta, 35 m from Gamma


def test_stations_without_coordinates_and_stops_without_coordinates_are_not_mapped():
    # Delta has no position: the same name does not help; the stop without a position has none
    assert evas(("a", "Delta", 50.5, 7.5, None), ("b", "Beta", None, None, None)) == {}


def test_a_station_without_a_name_maps_by_position_only():
    assert evas(("a", "Unnamed stop", 53.0, 10.0, None), ("b", "", 53.5, 10.5, None)) == {"a": "6"}


def test_equally_near_stations_of_one_name_go_to_the_smaller_eva():
    twins = pl.DataFrame(
        {"eva": ["9", "7"], "name": ["Twin", "Twin"], "lat": [50.0, 50.0], "lon": [7.0, 7.0]}
    )
    mapped = map_stops(stops(("a", "Twin", 50.0, 7.0, None)), twins)
    assert mapped["eva"].to_list() == ["7"]


def gruppen(*rows: tuple[str, str, float | None, float | None, str | None]) -> dict[str, str]:
    mapped = map_stops(stops(*rows), STATIONS)
    return dict(zip(mapped["eva"], mapped["gruppe"], strict=True))


def test_stops_of_one_parent_form_a_group_named_after_its_smallest_eva():
    assert gruppen(
        ("a", "Beta", 51.0, 8.0, "p"),
        ("b", "Alpha Hbf", 50.0, 7.0, "p"),
        ("c", "Gamma", 52.0, 9.0, None),
    ) == {"1": "1", "2": "1", "4": "4"}


def test_groups_that_share_an_eva_are_one_group():
    # {1, 3} and {2, 3} share EVA 3: all three are one group
    assert gruppen(
        ("a", "Alpha Hbf", 50.0, 7.0, "p"),
        ("b", "Alpha Hbf", 50.0, 7.02, "p"),
        ("c", "Beta", 51.0, 8.0, "q"),
        ("d", "Alpha Hbf", 50.0, 7.021, "q"),
    ) == {"1": "1", "3": "1", "2": "1"}


def test_a_chain_of_groups_across_feeds_is_one_group():
    # fv:P1 = {1, 5} and rv:P2 = {5, 7}: 7 shares a parent with 5, so it is in the group of 1
    chain = pl.DataFrame(
        {
            "eva": ["1", "5", "7"],
            "name": ["Alpha", "Beta", "Gamma"],
            "lat": [50.0, 50.001, 50.002],
            "lon": [7.0, 7.0, 7.0],
        }
    )
    mapped = map_stops(
        stops(
            ("fv:P1", "X", None, 7.0, None),
            ("fv:a", "Alpha", 50.0, 7.0, "fv:P1"),
            ("fv:b", "Beta", 50.001, 7.0, "fv:P1"),
            ("rv:P2", "Y", None, 7.0, None),
            ("rv:c", "Beta", 50.001, 7.0, "rv:P2"),
            ("rv:d", "Gamma", 50.002, 7.0, "rv:P2"),
        ),
        chain,
    )
    assert dict(zip(mapped["eva"], mapped["gruppe"], strict=True)) == {
        "1": "1",
        "5": "1",
        "7": "1",
    }


def places(*rows: tuple[str, str | None, float | None, float | None]) -> pl.DataFrame:
    """Rows are (eva, name, lat, lon)."""
    return pl.DataFrame(
        rows,
        schema={"eva": pl.String, "name": pl.String, "lat": pl.Float64, "lon": pl.Float64},
        orient="row",
    )


NO_LINKS = pl.DataFrame(schema={"link": pl.String, "eva": pl.String})


def table(stations: pl.DataFrame, links: pl.DataFrame = NO_LINKS) -> dict[str, str]:
    groups = station_groups(stations, links)
    assert groups.schema == {"eva": pl.String, "gruppe": pl.String}
    assert groups["eva"].is_sorted()
    return dict(zip(groups["eva"], groups["gruppe"], strict=True))


# Berlin Hbf has a main EVA and an S-Bahn EVA; 0.0027 degrees of latitude is 300 m
BERLIN = places(
    ("08098160", "Berlin Hbf", 52.5277, 13.369), ("08011160", "berlin-HBF", 52.525, 13.369)
)


def test_two_evas_of_one_name_300_m_apart_are_one_group():
    assert table(BERLIN) == {"08011160": "08011160", "08098160": "08011160"}


def test_two_stations_of_one_name_5_km_apart_stay_two_groups():
    assert table(places(("1", "Neustadt", 50.0, 7.0), ("2", "Neustadt", 50.045, 7.0))) == {
        "1": "1",
        "2": "2",
    }


def test_a_station_without_a_name_or_a_position_is_its_own_group():
    assert table(
        places(("1", "Alpha", 50.0, 7.0), ("2", None, 50.0, 7.0), ("3", "Alpha", None, None))
    ) == {"1": "1", "2": "2", "3": "3"}


def test_the_groups_chain_across_parent_stations_and_names():
    # 1 and 2 share a name 200 m apart, 2 and 3 a parent station, 3 and 4 a name 330 m apart;
    # 9 is only in the links, under one parent with 5
    stations = places(
        ("1", "Alpha", 50.0, 7.0),
        ("2", "Alpha", 50.0018, 7.0),
        ("3", "Beta", 51.0, 8.0),
        ("4", "Beta", 51.003, 8.0),
        ("5", "Gamma", 52.0, 9.0),
    )
    links = pl.DataFrame({"link": ["p", "p", "q", "q"], "eva": ["2", "3", "9", "5"]})
    assert table(stations, links) == {"1": "1", "2": "1", "3": "1", "4": "1", "5": "5", "9": "5"}


def test_a_stop_at_one_of_two_sibling_evas_takes_the_group_of_both():
    mapped = map_stops(stops(("a", "Berlin Hbf", 52.5277, 13.369, None)), BERLIN)
    assert mapped.rows() == [("a", "08098160", "08011160")]
