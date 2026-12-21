"""Compare two data folders file by file: the schema, the row count and the rows in order.

    uv run python scripts/compare_data.py <folder> <other folder> [pattern ...]

Compares the Parquet files matching the glob patterns (default `**/*.parquet`) in either folder,
prints one line per file (`equal`, or the first difference) and exits with 1 on any difference.
Reads both files slice by slice, so its own memory stays low."""

import sys
from pathlib import Path

import polars as pl

SLICE = 1_000_000


def compare(a: Path, b: Path) -> str:
    first, second = pl.scan_parquet(a), pl.scan_parquet(b)
    schema, other = first.collect_schema(), second.collect_schema()
    if schema != other:
        return f"schema {dict(schema)} != {dict(other)}"
    rows, other_rows = (lf.select(pl.len()).collect().item() for lf in (first, second))
    if rows != other_rows:
        return f"rows {rows} != {other_rows}"
    for start in range(0, rows, SLICE):
        x, y = first.slice(start, SLICE).collect(), second.slice(start, SLICE).collect()
        same = pl.select(pl.all_horizontal(x[c].eq_missing(y[c]) for c in x.columns)).to_series()
        if not same.all():
            i = same.arg_min() or 0
            return f"row {start + i} differs: {x.row(i)} != {y.row(i)}"
    return "equal"


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        sys.exit(__doc__)
    a, b = Path(argv[0]), Path(argv[1])
    patterns = argv[2:] or ["**/*.parquet"]
    names = sorted(
        {
            p.relative_to(f).as_posix()
            for f in (a, b)
            for pattern in patterns
            for p in f.glob(pattern)
        }
    )
    differ = False
    for name in names:
        only = [f for f in (a, b) if not (f / name).exists()]
        result = f"only in {b if only == [a] else a}" if only else compare(a / name, b / name)
        print(f"{name}: {result}", flush=True)
        differ |= result != "equal"
    if differ:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
