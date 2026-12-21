from pathlib import Path

import polars as pl
import pytest

from scripts.compare_data import main

TABLE = pl.DataFrame({"k": ["a", "b", None, "c"], "v": [1, None, 3, 4]})


def folders(tmp_path: Path, other: pl.DataFrame) -> tuple[Path, Path]:
    a, b = tmp_path / "a", tmp_path / "b"
    for folder, df in ((a, TABLE), (b, other)):
        (folder / "months" / "2026-11").mkdir(parents=True)
        df.write_parquet(folder / "t.parquet")
        df.write_parquet(folder / "months" / "2026-11" / "m.parquet")
    return a, b


def test_equal_folders_print_equal_per_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("scripts.compare_data.SLICE", 3)  # two slices
    main([str(p) for p in folders(tmp_path, TABLE)])
    assert capsys.readouterr().out.splitlines() == [
        "months/2026-11/m.parquet: equal",
        "t.parquet: equal",
    ]


@pytest.mark.parametrize(
    ("other", "message"),
    [
        (TABLE.with_columns(pl.col("v").cast(pl.Int32)), "schema"),
        (TABLE.head(3), "rows 4 != 3"),
        (TABLE.with_columns(v=pl.Series([1, None, 3, 5])), "row 3 differs: ('c', 4) != ('c', 5)"),
        (TABLE.with_columns(v=pl.Series([1, 2, 3, 4])), "row 1 differs: ('b', None) != ('b', 2)"),
        (TABLE.reverse(), "row 0 differs"),
    ],
)
def test_the_first_difference_is_named_and_exits_1(tmp_path, monkeypatch, capsys, other, message):
    monkeypatch.setattr("scripts.compare_data.SLICE", 3)
    with pytest.raises(SystemExit) as stop:
        main([str(p) for p in folders(tmp_path, other)])
    assert stop.value.code == 1
    assert message in capsys.readouterr().out


def test_a_file_in_one_folder_only_is_a_difference(tmp_path, capsys):
    a, b = folders(tmp_path, TABLE)
    (b / "t.parquet").unlink()
    TABLE.write_parquet(b / "extra.parquet")
    with pytest.raises(SystemExit):
        main([str(a), str(b)])
    out = capsys.readouterr().out
    assert "extra.parquet: only in" in out
    assert "t.parquet: only in" in out
