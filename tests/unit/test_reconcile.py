"""Our figure for a bill beside AWS's (METHODOLOGY §4, ADR-0046). All data here is made up."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA
from emissiongate.core import reconcile as core
from emissiongate.core.factors import Factors
from emissiongate.core.reconcile import Usage
from emissiongate.tools import aws_carbon

GATE = yaml.safe_load((PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8"))["gate"]
FACTORS = Factors.load()
KEY = ("2026-11", "us-east-1", "AmazonEC2")


def _use(name: str, amount: float, kind: str = "instance", region: str = "us-east-1") -> Usage:
    return Usage("2026-11", region, "AmazonEC2", kind, name, amount)


def test_the_range_is_the_golden_one() -> None:
    """G5: 17,520 hours of g5.2xlarge at 50% are 683.517 kg, from 263.097 to 1103.937."""
    ((row,), _) = core.rows(FACTORS, [_use("g5.2xlarge", 17520)], {KEY: 700.0}, GATE)
    assert row.kg_co2e == pytest.approx(683.517, abs=5e-4)
    assert row.kg_co2e_low == pytest.approx(263.097, abs=5e-4)
    assert row.kg_co2e_high == pytest.approx(1103.937, abs=5e-4)
    assert row.inside is True and row.rated_hours == 17520 and row.unrated_hours == 0


def test_a_volume_counts_for_its_month() -> None:
    """1000 GB of SSD in November: 1 TB x 1.2 W x 2 copies x 1.135 x 720 h = 1.96128 kWh."""
    ((row,), _) = core.rows(FACTORS, [_use("gp3", 1000, "volume")], {}, GATE)
    g = FACTORS.region_g_per_kwh("us-east-1").value
    assert row.kg_co2e == pytest.approx(1.96128 * g / 1000)
    assert [core.hours_in(m) for m in ("2026-02", "2028-02", "2026-12")] == [672, 696, 744]
    assert row.kg_co2e_low == row.kg_co2e_high == row.kg_co2e
    assert row.aws_kg_co2e is None and row.inside is None


def test_what_has_no_coefficient_is_counted_not_guessed() -> None:
    usage = [_use("m5.large", 100), _use("x99.mega", 300), _use("m5.large", 5, region="mars-1")]
    usage.append(_use("standard", 40, "volume"))
    ((row,), left_out) = core.rows(FACTORS, usage, {KEY: 0.0}, GATE)
    assert (row.rated_hours, row.unrated_hours, row.unrated_gb_months) == (100, 300, 40)
    assert row.inside is False  # AWS has 0; ours is above it, and stays so
    assert left_out == ["2026-11 mars-1 AmazonEC2: no grid intensity for the region"]


def test_what_only_aws_has_is_said() -> None:
    aws = {("2026-11", "GLOBAL", "AmazonEC2"): 5.0}
    rows, left_out = core.rows(FACTORS, [], aws, GATE)
    assert rows == [] and left_out == [
        "2026-11 GLOBAL AmazonEC2: AWS has a figure, the bill has no instance or volume"
    ]


BILL = [
    "line_item_line_item_type", "line_item_product_code", "line_item_usage_account_id",
    "line_item_usage_type", "line_item_usage_amount", "line_item_usage_start_date",
    "product_region_code", "product_instance_type",
]  # fmt: skip
CARBON = [
    "usage_account_id", "usage_period_start", "region_code", "product_code", "model_version",
    "total_scope_2_lbm_emissions_value", "total_scope_2_lbm_emissions_unit",
]  # fmt: skip


def _write(path: Path, columns: list[str], rows: list[tuple]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as fh:
        csv.writer(fh).writerows([columns, *rows])
    return path


def _bill(path: Path) -> Path:
    def row(kind: str, product: str, account: str, usage: str, amount: float, type_: str) -> tuple:
        day = "2026-11-03 00:00:00"
        return (kind, product, account, usage, amount, day, "us-east-1", type_)

    return _write(
        path,
        BILL,
        [
            row("Usage", "AmazonEC2", "acct-a", "BoxUsage:g5.2xlarge", 10000, "g5.2xlarge"),
            row("Usage", "AmazonEC2", "acct-a", "SpotUsage:g5.2xlarge", 7000, "g5.2xlarge"),
            row("DiscountedUsage", "AmazonEC2", "acct-a", "BoxUsage:g5.2xlarge", 520, "g5.2xlarge"),
            row(
                "SavingsPlanNegation", "AmazonEC2", "acct-a", "BoxUsage:g5.2xlarge", 9, "g5.2xlarge"
            ),
            row("Usage", "AmazonEC2", "acct-b", "BoxUsage:g5.2xlarge", 5, "g5.2xlarge"),
            row("Usage", "AmazonRDS", "acct-a", "Multi-AZUsage:db.r5.large", 50, "db.r5.large"),
            row("Usage", "AmazonS3", "acct-a", "TimedStorage-ByteHrs", 50, ""),
        ],
    )


def _carbon(path: Path, *more: tuple, unit: str = "MTCO2e", version: str = "v3.0.1") -> Path:
    month = "2026-11-01 00:00:00"
    return _write(
        path,
        CARBON,
        [
            ("acct-a", month, "us-east-1", "AmazonEC2", version, 0.4, unit),
            ("acct-a", month, "us-east-1", "AmazonEC2", version, 0.3, unit),
            ("acct-c", month, "us-east-1", "AmazonEC2", version, 99, unit),
            *more,
        ],
    )


def _run(tmp: Path, bill: Path, carbon: Path):  # type: ignore[no-untyped-def]
    args = ["reconcile", "--billing", str(bill), "--aws-carbon", str(carbon)]
    ran = CliRunner().invoke(app, [*args, "--out", str(tmp / "out")])
    path = tmp / "out" / "reconciliation.json"
    return ran, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_the_command_compares_the_accounts_in_both(tmp_path: Path) -> None:
    ran, found = _run(tmp_path, _bill(tmp_path / "cur.csv"), _carbon(tmp_path / "co2.csv"))
    assert ran.exit_code == 0, ran.output
    again, _ = _run(tmp_path, tmp_path / "cur.csv", tmp_path / "co2.csv")
    assert again.exit_code == 1 and "name a new directory" in " ".join(again.output.split())
    ec2, rds = found["rows"]
    assert ec2["rated_hours"] == 17520 and ec2["kg_co2e"] == pytest.approx(683.517, abs=5e-4)
    assert ec2["aws_kg_co2e"] == pytest.approx(700) and ec2["inside"] is True
    assert rds["product"] == "AmazonRDS" and rds["rated_hours"] == 100  # its standby counts
    assert rds["aws_kg_co2e"] is None
    assert (found["accounts_compared"], found["accounts_left_out"]) == (1, 2)
    assert found["aws_model_versions"] == ["v3.0.1"]
    assert (found["basis"], found["tier"], found["data_origin"]) == ("assumed", "annual", None)
    assert found["ledger_event_id"] and "Data origin: not declared" in ran.output
    everything = json.dumps(found) + ran.output
    assert "acct-" not in everything and "nothing is adjusted" in " ".join(ran.output.split())
    blobs = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "out").rglob("*.json"))
    assert "acct-" not in blobs


def test_what_each_usage_type_counts_as(tmp_path: Path) -> None:
    def line(product: str, usage: str, type_: str, amount: float) -> tuple:
        day = "2026-11-03 00:00:00"
        return ("Usage", product, "acct-a", usage, amount, day, "us-east-1", type_)

    rows = [
        line("AmazonEC2", "USE1-HostBoxUsage:m5.large", "m5.large", 1),
        line("AmazonEC2", "DedicatedUsage:m5.large", "m5.large", 2),
        line("AmazonEC2", "HostUsage:m5", "", 9),  # the host itself: its instances are counted
        line("AmazonEC2", "EBSOptimized:m4.large", "m4.large", 9),  # a fee
        line("AmazonEC2", "CPUCredits:t3", "t3.large", 9),
        line("AmazonEC2", "EBS:VolumeUsage", "", 3),
        line("AmazonEC2", "USE1-EBS:VolumeUsage.piops", "", 4),
        line("AmazonEC2", "EBS:VolumeUsage.gp3", "", 5),
        line("AmazonEC2", "EBS:VolumeP-IOPS.piops", "", 9),
        line("AmazonEC2", "EBS:SnapshotUsage", "", 9),
        line("AmazonRDS", "InstanceUsageIOOptimized:db.r6g.large", "db.r6g.large", 6),
        line("AmazonRDS", "EU-Multi-AZClusterUsage:db.r6gd.large", "db.r6gd.large", 7),
        line("AmazonRDS", "EU-Multi-AZUsage:db.r5.large", "db.r5.large", 8),
    ]
    usage, *_ = aws_carbon.read(
        _write(tmp_path / "cur.csv", BILL, rows), _carbon(tmp_path / "c.csv")
    )
    assert sorted((u.kind, u.name, u.amount) for u in usage) == [
        ("instance", "cluster of db.r6gd.large", 7),
        ("instance", "db.r5.large", 16),
        ("instance", "db.r6g.large", 6),
        ("instance", "m5.large", 3),
        ("volume", "gp3", 5),
        ("volume", "io1", 4),
        ("volume", "standard", 3),
    ]
    assert not FACTORS.has_instance("cluster of db.r6gd.large")


@pytest.mark.parametrize("case", ["unit", "versions", "versions by account", "accounts", "file"])
def test_exports_that_cannot_be_compared_are_refused(tmp_path: Path, case: str) -> None:
    bill, co2 = _bill(tmp_path / "cur.csv"), tmp_path / "co2.csv"
    if case == "unit":
        _carbon(co2, unit="kg")
    elif case == "versions":
        month = "2026-11-01 00:00:00"
        _carbon(co2, ("acct-a", month, "us-east-1", "AmazonEC2", "v2", 0.1, "MTCO2e"))
    elif case == "versions by account":  # each account alone is consistent
        month = "2026-11-01 00:00:00"
        _carbon(co2, ("acct-b", month, "us-east-1", "AmazonEC2", "v2", 0.1, "MTCO2e"))
    elif case == "accounts":
        month = "2026-11-01 00:00:00"
        _write(co2, CARBON, [("z", month, "us-east-1", "AmazonEC2", "v3", 1, "MTCO2e")])
    else:
        co2.write_text("a,b\n1,2\n", encoding="utf-8")
    ran, found = _run(tmp_path, bill, co2)
    assert ran.exit_code == 1 and found is None and "Cannot compare" in ran.output
