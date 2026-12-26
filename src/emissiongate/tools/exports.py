"""Reads AWS data exports that a customer already has: Parquet or CSV files, with DuckDB (ADR-0019).

No network and no cloud credentials. Queries only aggregate, so no account or resource leaves here.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb


def fetch(
    path: Path, error: Callable[[str], Exception], *queries: str
) -> list[list[tuple[Any, ...]]]:
    """The rows of each query. `{read}` in one stands for all files of the export."""
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    parquet = [str(p) for p in files if p.name.endswith(".parquet")]
    texts = [str(p) for p in files if p.name.endswith((".csv", ".csv.gz"))]
    if bool(parquet) == bool(texts):
        raise error(f"{path.name} must have either Parquet or CSV files of the export")
    read = "read_parquet(?)" if parquet else "read_csv(?, header=true, all_varchar=true)"
    try:
        with connect() as con:
            return [
                con.execute(q.replace("{read}", read), [parquet or texts]).fetchall()
                for q in queries
            ]
    except duckdb.Error as exc:
        raise error(f"{path.name}: {str(exc).splitlines()[0][:200]}") from exc


def connect() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(
        ":memory:",
        config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"},
    )
