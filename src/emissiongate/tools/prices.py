"""Makes the gate's price file from a price list or a billing export (ADR-0043).

Both are files that the customer downloaded or exported. Nothing here uses the network or cloud
credentials (ADR-0019), and the result has prices only: no account, resource or tag.
"""

from __future__ import annotations

import csv
import itertools
from pathlib import Path

import duckdb

from emissiongate.core.prices import PriceError, Prices

# On demand, Linux, shared tenancy, nothing pre-installed: the price people compare types by. A type
# with two prices here is left out, because the file does not say which one is meant.
LIST_COMPUTE = """
SELECT "Region Code", "Instance Type", min("PricePerUnit"::DOUBLE), count(DISTINCT "PricePerUnit")
FROM read_csv(?, skip=5, header=true, all_varchar=true)
WHERE "TermType" = 'OnDemand' AND "Product Family" LIKE 'Compute Instance%'
  AND "Tenancy" = 'Shared' AND "Operating System" = 'Linux' AND "Pre Installed S/W" = 'NA'
  AND "CapacityStatus" = 'Used' AND "License Model" = 'No License required'
  AND "Unit" = 'Hrs' AND "Currency" = 'USD' AND "PricePerUnit"::DOUBLE > 0
GROUP BY ALL ORDER BY ALL
"""
LIST_STORAGE = """
SELECT "Region Code", "Volume API Name", min("PricePerUnit"::DOUBLE), count(DISTINCT "PricePerUnit")
FROM read_csv(?, skip=5, header=true, all_varchar=true)
WHERE "TermType" = 'OnDemand' AND "Product Family" = 'Storage'
  AND regexp_matches("usageType", 'EBS:VolumeUsage(\\.[a-z0-9]+)?$')
  AND "Unit" IN ('GB-Mo', 'GB-month') AND "Currency" = 'USD' AND "PricePerUnit"::DOUBLE > 0
GROUP BY ALL ORDER BY ALL
"""
# What an hour cost on average, commitments shared out: AWS's own effective cost. Not spot, and not
# Multi-AZ databases, whose one hour is of two instances.
BILLED = """
WITH line AS (
  SELECT product_region_code AS region, product_instance_type AS type,
    line_item_usage_type AS usage, line_item_usage_amount::DOUBLE AS amount,
    CASE line_item_line_item_type
      WHEN 'DiscountedUsage' THEN reservation_effective_cost::DOUBLE
      WHEN 'SavingsPlanCoveredUsage' THEN savings_plan_savings_plan_effective_cost::DOUBLE
      ELSE line_item_unblended_cost::DOUBLE END AS cost
  FROM {read}
  WHERE line_item_line_item_type IN ('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')
)
SELECT region, {name}, sum(cost) / sum(amount), 1 FROM line
WHERE regexp_matches(usage, '{usage}') AND region <> '' AND {name} <> ''
GROUP BY ALL HAVING sum(amount) > 0 AND sum(cost) > 0 ORDER BY ALL
"""
COMPUTE = dict(name="type", usage="(^|-)(BoxUsage|InstanceUsage|NodeUsage):")
STORAGE = dict(
    name="regexp_extract(usage, 'EBS:VolumeUsage\\.([a-z0-9]+)$', 1)",
    usage="EBS:VolumeUsage\\.(gp2|gp3|st1|sc1)$",
)


def _table(rows: list[tuple]) -> tuple[dict[str, dict[str, float]], int]:
    """(prices by region and type, how many were left out)."""
    out: dict[str, dict[str, float]] = {}
    left = 0
    for region, name, price, different in rows:
        if not region or not name:
            continue
        if different != 1:
            left += 1
            continue
        out.setdefault(region, {})[name] = price
    return out, left


def _connect() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(
        ":memory:",
        config={"autoinstall_known_extensions": "false", "autoload_known_extensions": "false"},
    )


def from_price_list(paths: list[Path]) -> tuple[Prices, int]:
    """AWS's price list of EC2 for one or more regions, as CSV. (prices, types left out)"""
    compute: dict[str, dict[str, float]] = {}
    storage: dict[str, dict[str, float]] = {}
    left, dates = 0, set()
    for path in paths:
        with path.open(encoding="utf-8", newline="") as fh:
            first = list(itertools.islice(csv.reader(fh), 5))
        head = dict(row for row in first if len(row) == 2)
        if head.get("OfferCode") != "AmazonEC2" or head.get("FormatVersion") != "v1.0":
            raise PriceError(f"{path.name} is not AWS's price list of AmazonEC2 as CSV, v1.0")
        dates.add(head.get("Publication Date", "")[:10])
        try:
            with _connect() as con:
                for query, into in ((LIST_COMPUTE, compute), (LIST_STORAGE, storage)):
                    found, some = _table(con.execute(query, [str(path)]).fetchall())
                    left += some
                    for region, prices in found.items():
                        into.setdefault(region, {}).update(prices)
        except duckdb.Error as exc:
            raise PriceError(f"{path.name}: {str(exc).splitlines()[0][:200]}") from exc
    return _prices("aws-price-list", min(dates, default=""), compute, storage), left


def from_billing(path: Path) -> Prices:
    """A Cost and Usage Report 2.0 export: one file, or a directory of them."""
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    parquet = [str(p) for p in files if p.name.endswith(".parquet")]
    texts = [str(p) for p in files if p.name.endswith((".csv", ".csv.gz"))]
    if bool(parquet) == bool(texts):
        raise PriceError(f"{path.name} must have either Parquet or CSV files of the export")
    read = "read_parquet(?)" if parquet else "read_csv(?, header=true, all_varchar=true)"
    try:
        with _connect() as con:
            source = [parquet or texts]
            seen, last = con.execute(
                "SELECT list(DISTINCT line_item_currency_code), "
                f"max(line_item_usage_start_date)::VARCHAR FROM {read}",
                source,
            ).fetchone() or ([], None)
            if {c for c in seen or [] if c} != {"USD"}:
                raise PriceError("the export is not in USD, and no exchange rate is made up")
            compute, _ = _table(con.execute(BILLED.format(read=read, **COMPUTE), source).fetchall())
            storage, _ = _table(con.execute(BILLED.format(read=read, **STORAGE), source).fetchall())
    except duckdb.Error as exc:
        raise PriceError(f"{path.name}: {str(exc).splitlines()[0][:200]}") from exc
    return _prices("billing", (last or "")[:10], compute, storage)


def _prices(source: str, as_of: str, compute: dict, storage: dict) -> Prices:
    if not compute and not storage:
        raise PriceError("no price of an instance or a volume was found")
    try:
        return Prices(
            source=source,  # type: ignore[arg-type]
            as_of=as_of,
            instance_usd_per_hour=compute,
            storage_usd_per_gb_month=storage,
        )
    except ValueError as exc:
        raise PriceError(str(exc).splitlines()[0][:200]) from exc
