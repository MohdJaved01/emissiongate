"""Prices from the customer's own files (ADR-0043). Every price in this test is made up."""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.core import prices as core
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors
from emissiongate.tools import prices as tool

GATE = {"assumed_utilisation_band": [0.10, 0.90], "assumed_gpu_utilisation": 0.50}
COLUMNS = [
    "TermType", "Unit", "PricePerUnit", "Currency", "Product Family", "Instance Type", "Tenancy",
    "Operating System", "License Model", "usageType", "CapacityStatus", "Pre Installed S/W",
    "Region Code", "Volume API Name",
]  # fmt: skip


def _offer(price: str, **other: str) -> dict[str, str]:
    row = {
        "TermType": "OnDemand",
        "Unit": "Hrs",
        "PricePerUnit": price,
        "Currency": "USD",
        "Product Family": "Compute Instance",
        "Instance Type": "m5.large",
        "Tenancy": "Shared",
        "Operating System": "Linux",
        "License Model": "No License required",
        "usageType": "EU-BoxUsage:m5.large",
        "CapacityStatus": "Used",
        "Pre Installed S/W": "NA",
        "Region Code": "eu-west-1",
        "Volume API Name": "",
    }
    return row | {k.replace("_", " "): v for k, v in other.items()}


def _price_list(path: Path, rows: list[dict[str, str]], offer: str = "AmazonEC2") -> Path:
    with path.open("w", encoding="utf-8", newline="") as fh:
        out = csv.writer(fh, quoting=csv.QUOTE_ALL)
        out.writerow(["FormatVersion", "v1.0"])
        out.writerow(["Disclaimer", "made up for a test, not a price of anyone"])
        out.writerow(["Publication Date", "2026-12-24T17:23:08Z"])
        out.writerow(["Version", "1"])
        out.writerow(["OfferCode", offer])
        out.writerow(COLUMNS)
        out.writerows([[r[c] for c in COLUMNS] for r in rows])
    return path


def test_a_price_list_gives_the_on_demand_price_of_linux(tmp_path: Path) -> None:
    volume = {"Product_Family": "Storage", "Unit": "GB-Mo", "Instance_Type": ""}
    rows = [
        _offer("0.5000000000"),
        _offer("0.9", Operating_System="Windows"),
        _offer("0.4", Tenancy="Dedicated"),
        _offer("0.0", CapacityStatus="AllocatedCapacityReservation"),
        _offer("0.3", TermType="Reserved"),
        _offer("0.7", Instance_Type="m5.xlarge"),
        _offer("0.8", Instance_Type="m5.xlarge"),  # two prices: which one is not known
        _offer("0.10", usageType="EU-EBS:VolumeUsage.gp3", **volume) | {"Volume API Name": "gp3"},
        _offer("0.20", usageType="EU-EBS:VolumeUsage.MULTI_AZ_1.gp3", **volume)
        | {"Volume API Name": "gp3"},
        _offer("0.12", usageType="EU-EBS:VolumeUsage.io2", **volume) | {"Volume API Name": "io2"},
    ]
    found, left = tool.from_price_list([_price_list(tmp_path / "ec2.csv", rows)])
    assert found.source == "aws-price-list" and found.as_of == "2026-12-24" and left == 1
    assert found.instance_usd_per_hour == {"eu-west-1": {"m5.large": 0.5}}
    assert found.storage_usd_per_gb_month == {"eu-west-1": {"gp3": 0.1}}


def test_another_offer_is_refused(tmp_path: Path) -> None:
    path = _price_list(tmp_path / "rds.csv", [_offer("1")], "AmazonRDS")
    with pytest.raises(core.PriceError, match="AmazonEC2"):
        tool.from_price_list([path])
    (tmp_path / "x.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(core.PriceError):
        tool.from_price_list([tmp_path / "x.csv"])


BILL = [
    "line_item_line_item_type", "line_item_usage_type", "line_item_usage_amount",
    "line_item_unblended_cost", "reservation_effective_cost",
    "savings_plan_savings_plan_effective_cost", "line_item_currency_code",
    "line_item_usage_start_date", "product_region_code", "product_instance_type",
    "line_item_usage_account_id", "line_item_product_code", "line_item_operation",
]  # fmt: skip


def _bill(path: Path, rows: list[tuple], currency: str = "USD") -> Path:
    with path.open("w", encoding="utf-8", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(BILL)
        for kind, usage, amount, cost, reserved, plan, instance, *more in rows:
            product, operation = more or (
                ("AmazonRDS", "CreateDBInstance:0002")
                if instance.startswith("db.")
                else ("AmazonEC2", "RunInstances")
            )
            day = "2026-11-30 23:00:00"
            row = [kind, usage, amount, cost, reserved, plan, currency, day, "eu-west-1"]
            row.extend((instance, "acct", product, operation))
            out.writerow(row)
    return path


def test_a_billing_export_gives_the_effective_cost(tmp_path: Path) -> None:
    """10 hours at 1, 10 reserved at 0.5 and 20 under a plan at 0.25: 20 for 40 hours."""
    path = _bill(
        tmp_path / "cur.csv",
        [
            ("Usage", "EU-BoxUsage:m5.large", 10, 10, "", "", "m5.large"),
            ("DiscountedUsage", "EU-BoxUsage:m5.large", 10, 0, 5, "", "m5.large"),
            ("SavingsPlanCoveredUsage", "EU-BoxUsage:m5.large", 20, 20, "", 5, "m5.large"),
            ("SavingsPlanNegation", "EU-BoxUsage:m5.large", 20, -20, "", "", "m5.large"),
            ("Tax", "", "", 3, "", "", ""),
            ("Usage", "EU-SpotUsage:m5.large", 100, 1, "", "", "m5.large"),
            ("Usage", "EU-InstanceUsage:db.r5.large", 4, 2, "", "", "db.r5.large"),
            ("Usage", "EU-Multi-AZUsage:db.r5.large", 4, 4, "", "", "db.r5.large"),
            ("Usage", "EU-EBS:VolumeUsage.gp3", 50, 4, "", "", ""),
        ],
    )
    found = tool.from_billing(path)
    assert found.instance_usd_per_hour == {
        "eu-west-1": {"m5.large": pytest.approx(0.5), "db.r5.large": pytest.approx(0.5)}
    }
    assert found.storage_usd_per_gb_month == {"eu-west-1": {"gp3": pytest.approx(0.08)}}
    assert (found.source, found.as_of) == ("billing", "2026-11-30")
    assert "acct" not in found.model_dump_json()


def test_other_products_with_the_same_names_are_not_mixed_in(tmp_path: Path) -> None:
    """Windows and EMR's surcharge have the usage type of Linux; Neptune has RDS's type names."""
    box, db = "EU-BoxUsage:m5.large", "EU-InstanceUsage:db.r5.large"
    rows = [
        ("Usage", box, 10, 1, "", "", "m5.large"),
        ("Usage", box, 10, 1.9, "", "", "m5.large", "AmazonEC2", "RunInstances:0002"),
        ("Usage", box, 10, 0.2, "", "", "m5.large", "ElasticMapReduce", "RunInstances"),
        ("Usage", db, 10, 2, "", "", "db.r5.large"),
        ("Usage", db, 10, 3, "", "", "db.r5.large", "AmazonNeptune", "CreateDBInstance"),
    ]
    found = tool.from_billing(_bill(tmp_path / "cur.csv", rows))
    assert found.instance_usd_per_hour == {"eu-west-1": {"m5.large": pytest.approx(0.1)}}


def test_a_directory_of_parquet_files_is_read_too(tmp_path: Path) -> None:
    import duckdb

    row = ("Usage", "EU-BoxUsage:m5.large", 10, 5, "", "", "m5.large")
    source = _bill(tmp_path / "cur.csv", [row])
    export = tmp_path / "export" / "BILLING_PERIOD=2026-11"
    export.mkdir(parents=True)
    number = "TRY_CAST(line_item_usage_amount AS DOUBLE) AS line_item_usage_amount"
    duckdb.sql(
        f"COPY (SELECT * REPLACE ({number}) FROM read_csv('{source.as_posix()}', header=true)) "
        f"TO '{(export / 'a.snappy.parquet').as_posix()}' (FORMAT parquet)"
    )
    (export.parent / "Manifest.json").write_text("{}", encoding="utf-8")
    found = tool.from_billing(tmp_path / "export")
    assert found.instance_usd_per_hour == {"eu-west-1": {"m5.large": pytest.approx(0.5)}}
    assert found.as_of == "2026-11-30"
    with pytest.raises(core.PriceError, match="either"):
        tool.from_billing(tmp_path)  # a CSV and a Parquet of the same bill would count twice


def test_another_currency_is_refused(tmp_path: Path) -> None:
    row = ("Usage", "EU-BoxUsage:m5.large", 10, 10, "", "", "m5.large")
    with pytest.raises(core.PriceError, match="USD"):
        tool.from_billing(_bill(tmp_path / "cur.csv", [row], "EUR"))


def test_the_command_writes_a_file_the_gate_reads(tmp_path: Path) -> None:
    source = _price_list(tmp_path / "ec2.csv", [_offer("0.5")])
    out = tmp_path / "data" / "prices.json"
    ran = CliRunner().invoke(app, ["prices", "--price-list", str(source), "--out", str(out)])
    assert ran.exit_code == 0, ran.output
    found = core.parse(json.loads(out.read_text(encoding="utf-8")))
    assert found.hour("eu-west-1", "m5.large") == 0.5
    both = ["prices", "--price-list", str(source), "--billing", str(source), "--out", str(out)]
    assert CliRunner().invoke(app, both).exit_code == 2
    assert CliRunner().invoke(app, ["prices", "--out", str(out)]).exit_code == 2


@pytest.mark.parametrize(
    "wrong",
    [
        [],
        {"source": "synthetic"},
        {"source": "aws-price-list", "currency": "EUR"},
        {"source": "aws-price-list", "as_of": "[x](https://evil.example)"},
        {"source": "aws-price-list", "instance_usd_per_hour": {"eu-west-1": {"m5.large": 0}}},
        {"source": "aws-price-list", "instance_usd_per_hour": {"eu-west-1": {"m5.large": -1}}},
        {"source": "aws-price-list", "instance_usd_per_hour": {"eu-west-1": {"<b>": 1}}},
        {"source": "aws-price-list", "extra": 1},
    ],
)
def test_a_file_that_does_not_fit_is_refused(wrong: object) -> None:
    with pytest.raises(core.PriceError):
        core.parse(wrong)


def test_a_price_belongs_to_its_region() -> None:
    prices = core.Prices(
        source="aws-price-list",
        instance_usd_per_hour={"eu-west-1": {"m5.large": 0.5}, "us-east-1": {"m5.large": 0.4}},
    )
    factors = Factors.load()

    def cost(before: str, after: str) -> float | None:
        sides = (pj.UnitState("m5.large", 2, r, 8760.0) for r in (before, after))
        return pj.project("x", *sides, None, factors, GATE, prices).usd_yr_delta

    assert cost("eu-west-1", "us-east-1") == pytest.approx(-0.1 * 2 * 8760)
    assert cost("eu-west-1", "eu-west-2") is None  # not another region's price


def _load(data_dir: Path):  # type: ignore[no-untyped-def]
    from emissiongate.core.ledger import Ledger
    from emissiongate.orchestrator import pricing

    ledger = Ledger(data_dir / "ledger.sqlite", "r", lambda: datetime(2026, 1, 1, tzinfo=UTC))
    try:
        return pricing.load(data_dir, ledger, "COLLECTING", "collector")
    finally:
        ledger.close()


def test_the_customers_file_comes_before_the_demos(tmp_path: Path) -> None:
    demo = {"synthetic": True, "instance_usd_per_hour_synthetic": {"m5.large": 9.0}}
    (tmp_path / core.SYNTHETIC_FILE).write_text(json.dumps(demo), encoding="utf-8")
    prices, problem = _load(tmp_path)
    assert problem is None and prices.source == "synthetic"
    assert prices.hour("eu-west-1", "m5.large") == 9.0
    own = core.Prices(source="billing", instance_usd_per_hour={"eu-west-1": {"m5.large": 0.5}})
    (tmp_path / core.FILE).write_text(own.model_dump_json(), encoding="utf-8")
    prices, _ = _load(tmp_path)
    assert (prices.source, prices.hour("eu-west-1", "m5.large")) == ("billing", 0.5)


@pytest.mark.parametrize("text", ["{", "[]", '{"source": "billing", "currency": "EUR"}', "\xff"])
def test_an_unusable_file_leaves_the_cost_unknown_and_says_so(tmp_path: Path, text: str) -> None:
    """And the demo's prices never stand in for the customer's."""
    demo = {"synthetic": True, "instance_usd_per_hour_synthetic": {"m5.large": 9.0}}
    (tmp_path / core.SYNTHETIC_FILE).write_text(json.dumps(demo), encoding="utf-8")
    (tmp_path / core.FILE).write_bytes(text.encode("latin-1"))
    prices, problem = _load(tmp_path)
    assert prices is None and "cost is unknown" in problem


def test_no_file_is_no_problem(tmp_path: Path) -> None:
    assert _load(tmp_path) == (None, None)
