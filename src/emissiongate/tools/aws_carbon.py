"""A month's usage from the bill and AWS's carbon figures for it, from their exports (ADR-0046)."""

from __future__ import annotations

from pathlib import Path

from emissiongate.core.reconcile import Key, Usage
from emissiongate.tools.exports import fetch


class ExportError(ValueError):
    """An export cannot be used."""


# Instances, however they are paid, and volumes. An hour of a Multi-AZ database is of two instances.
USAGE = r"""
WITH line AS (
  SELECT left(line_item_usage_start_date::VARCHAR, 7) AS month, product_region_code AS region,
    line_item_product_code AS product, line_item_usage_account_id::VARCHAR AS account,
    line_item_usage_type AS usage, product_instance_type AS type,
    line_item_usage_amount::DOUBLE AS amount
  FROM {read}
  WHERE line_item_line_item_type IN ('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')
    AND line_item_product_code IN ('AmazonEC2', 'AmazonRDS')
)
SELECT account, month, region, product, 'instance', type,
  sum(amount * CASE WHEN regexp_matches(usage, '(^|-)Multi-AZUsage:') THEN 2 ELSE 1 END)
FROM line
WHERE regexp_matches(usage, '(^|-)(BoxUsage|SpotUsage|DedicatedUsage|InstanceUsage|Multi-AZUsage):')
  AND type <> '' AND region <> ''
GROUP BY ALL
UNION ALL
SELECT account, month, region, product, 'volume',
  regexp_extract(usage, 'EBS:VolumeUsage\.([a-z0-9]+)$', 1), sum(amount)
FROM line WHERE regexp_matches(usage, 'EBS:VolumeUsage\.[a-z0-9]+$') AND region <> ''
GROUP BY ALL ORDER BY ALL
"""
CARBON = """
SELECT usage_account_id::VARCHAR, left(usage_period_start::VARCHAR, 7), region_code, product_code,
  sum(total_scope_2_lbm_emissions_value::DOUBLE), count(DISTINCT model_version::VARCHAR),
  any_value(model_version::VARCHAR), list(DISTINCT total_scope_2_lbm_emissions_unit)
FROM {read} WHERE product_code IN ('AmazonEC2', 'AmazonRDS')
GROUP BY ALL ORDER BY ALL
"""


def read(bill: Path, carbon: Path) -> tuple[list[Usage], dict[Key, float], list[str], int, int]:
    """(usage, AWS's kg, its model versions, accounts in both, accounts in one). Only the accounts
    in both files are compared: the totals would otherwise be of different things."""
    (lines,) = fetch(bill, ExportError, USAGE)
    (reported,) = fetch(carbon, ExportError, CARBON)
    if not lines:
        raise ExportError(f"{bill.name} has no usage of EC2 or RDS")
    if not reported:
        raise ExportError(f"{carbon.name} has no figure for EC2 or RDS")
    billed, seen = {x[0] for x in lines}, {x[0] for x in reported}
    both = billed & seen
    if not both:
        raise ExportError("the two files have no account in common")
    kg: dict[Key, float] = {}
    for account, month, region, product, tonnes, versions, _, units in reported:
        if versions != 1:
            raise ExportError(f"{carbon.name} has {month} from {versions} versions of AWS's model")
        if units != ["MTCO2e"]:
            raise ExportError(f"{carbon.name} is not in MTCO2e")
        if account in both and tonnes is not None:
            key = (month, region, product)
            kg[key] = kg.get(key, 0.0) + tonnes * 1000.0
    usage = [Usage(*x[1:]) for x in lines if x[0] in both]
    models = sorted({x[6] for x in reported if x[0] in both and x[6]})
    return usage, kg, models, len(both), len(billed ^ seen)
