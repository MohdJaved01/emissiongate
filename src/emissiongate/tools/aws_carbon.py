"""A month's usage from the bill and AWS's carbon figures for it, from their exports (ADR-0046)."""

from __future__ import annotations

from pathlib import Path

from emissiongate.core.reconcile import Key, Usage
from emissiongate.tools.exports import fetch


class ExportError(ValueError):
    """An export cannot be used."""


# Instances, however they are paid, and volumes. An hour of a Multi-AZ database is of two instances.
# How many a Multi-AZ cluster has is not on the bill, so its hours count as having no factor.
USAGE = r"""
WITH line AS (
  SELECT left(line_item_usage_start_date::VARCHAR, 7) AS month, product_region_code AS region,
    line_item_product_code AS product, line_item_usage_account_id::VARCHAR AS account,
    regexp_replace(line_item_usage_type, '^[A-Z0-9]+-(BoxU|SpotU|Ded|HostB|Inst|Multi|EBS)', '\1')
      AS usage,
    product_instance_type AS type, line_item_usage_amount::DOUBLE AS amount
  FROM {read}
  WHERE line_item_line_item_type IN ('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')
    AND line_item_product_code IN ('AmazonEC2', 'AmazonRDS')
), kind AS (
  SELECT *, split_part(usage, ':', 1) AS way, split_part(usage, ':', 2) AS what FROM line
)
SELECT account, month, region, product, 'instance',
  CASE way WHEN 'Multi-AZClusterUsage' THEN 'cluster of ' || type ELSE type END,
  sum(amount * CASE WHEN way LIKE 'Multi-AZUsage%' THEN 2 ELSE 1 END)
FROM kind
WHERE way IN ('BoxUsage', 'SpotUsage', 'DedicatedUsage', 'HostBoxUsage', 'InstanceUsage',
    'InstanceUsageIOOptimized', 'Multi-AZUsage', 'Multi-AZClusterUsage')
  AND type <> '' AND region <> ''
GROUP BY ALL
UNION ALL
SELECT account, month, region, product, 'volume',
  CASE what WHEN 'VolumeUsage' THEN 'standard' WHEN 'VolumeUsage.piops' THEN 'io1'
    ELSE split_part(what, '.', 2) END, sum(amount)
FROM kind
WHERE way = 'EBS' AND regexp_matches(what, '^VolumeUsage(\.[a-z0-9]+)?$') AND region <> ''
GROUP BY ALL ORDER BY ALL
"""
CARBON = """
SELECT usage_account_id::VARCHAR, left(usage_period_start::VARCHAR, 7), region_code, product_code,
  sum(total_scope_2_lbm_emissions_value::DOUBLE), list(DISTINCT model_version::VARCHAR),
  list(DISTINCT total_scope_2_lbm_emissions_unit)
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
    models: dict[str, set[str]] = {}  # by month
    for account, month, region, product, tonnes, versions, units in reported:
        if account not in both:
            continue
        models.setdefault(month, set()).update(v for v in versions if v)
        if len(models[month]) > 1:
            raise ExportError(f"{carbon.name} has {month} from several versions of AWS's model")
        if units != ["MTCO2e"]:
            raise ExportError(f"{carbon.name} is not in MTCO2e")
        if tonnes is not None:
            key = (month, region, product)
            kg[key] = kg.get(key, 0.0) + tonnes * 1000.0
    usage = [Usage(*x[1:]) for x in lines if x[0] in both]
    return usage, kg, sorted(set().union(*models.values())), len(both), len(billed ^ seen)
