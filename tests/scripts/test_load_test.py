import pytest

from scripts.load_test import RELATIONS, summary


def test_summary_is_the_median_and_the_slowest_time():
    assert summary([3.0, 1.0, 2.0]) == (2.0, 3.0)
    assert summary([4.0, 1.0, 2.0, 3.0]) == (2.5, 4.0)


def test_summary_of_no_times_is_an_error():
    with pytest.raises(ValueError):
        summary([])


def test_there_are_ten_distinct_relations_of_eva_numbers():
    assert len(set(RELATIONS)) == 10
    assert all(len(e) == 8 and e.isdigit() for pair in RELATIONS for e in pair)
