"""A missing price makes the cost unknown, never the carbon (METHODOLOGY §3b)."""

from __future__ import annotations

import dataclasses

import pytest
import yaml

from emissiongate.agents import reporter
from emissiongate.config import PACKAGE_DATA, load_settings
from emissiongate.contracts import Fact, GateResult, Projection, ResourceChange
from emissiongate.core import figures
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors
from emissiongate.core.prices import Prices, synthetic
from emissiongate.core.verdict import verdict

GATE = yaml.safe_load((PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8"))["gate"]
FACTORS = Factors.load()
SIX = pj.UnitState("m5.2xlarge", 6, "eu-west-1", 8760.0)
TEN = dataclasses.replace(SIX, count=10)
PRICES = synthetic({"m5.2xlarge": 0.4})
OBSERVED = pj.Observed(0.2, None, 0.4)


def _project(prices: Prices | None, observed: pj.Observed | None = OBSERVED) -> Projection:
    return pj.project("aws_autoscaling_group.a", SIX, TEN, observed, FACTORS, GATE, prices)


@pytest.mark.parametrize("observed", [None, OBSERVED], ids=["assumed", "observed"])
@pytest.mark.parametrize(
    "prices", [None, synthetic({}), synthetic({"m6i.large": 1.0})], ids=["none", "empty", "other"]
)
def test_carbon_is_the_same_with_and_without_a_price(prices, observed) -> None:
    priced, unpriced = _project(PRICES, observed), _project(prices, observed)
    assert priced.quantified and unpriced.quantified and unpriced.reason is None
    assert priced.usd_yr_delta == pytest.approx(0.4 * 4 * 8760)
    assert unpriced.usd_yr_delta is None  # unknown, not zero
    drop = {"usd_yr_delta"}
    assert priced.model_dump(exclude=drop) == unpriced.model_dump(exclude=drop)
    assert verdict("pass", [priced], GATE) == verdict("pass", [unpriced], GATE)


def test_a_price_missing_on_one_side_only_is_unknown() -> None:
    after = dataclasses.replace(SIX, instance_type="m7g.2xlarge")
    p = pj.project("a", SIX, after, OBSERVED, FACTORS, GATE, PRICES)
    assert p.quantified and p.usd_yr_delta is None


@pytest.mark.parametrize("observed", [None, OBSERVED], ids=["assumed", "observed"])
def test_an_unchanged_resource_costs_nothing_more_even_without_prices(observed) -> None:
    p = pj.project("a", SIX, SIX, observed, FACTORS, GATE, None)
    assert p.usd_yr_delta == 0.0


def test_a_resource_that_is_not_quantified_has_no_cost_either() -> None:
    odd = dataclasses.replace(TEN, instance_type="x9.mega")
    p = pj.project("a", SIX, odd, OBSERVED, FACTORS, GATE, PRICES)
    assert not p.quantified and p.usd_yr_delta is None


def _comment(
    *usd: float | None,
    extra: list | None = None,
    origin: str | None = None,
    source: str | None = "synthetic",
) -> str:
    rows = [
        _project(PRICES).model_copy(update={"address": f"aws_x.r{i}", "usd_yr_delta": u})
        for i, u in enumerate(usd)
    ]
    rows += extra or []
    changes = [
        ResourceChange(
            address=p.address,
            change="changed",
            carbon_relevant=True,
            before={"instance_type": "m5.2xlarge", "count": "6", "region": "eu-west-1"},
            after={"instance_type": "m5.2xlarge", "count": "10", "region": "eu-west-1"},
        )
        for p in rows
    ]
    status, _, totals = verdict("pass", rows, GATE)
    result = GateResult(
        pr_number=7,
        base_sha="b" * 40,
        head_sha="a" * 40,
        status=status,
        net_kg_co2e_yr=totals.net,
        net_kg_co2e_yr_low=totals.low,
        net_kg_co2e_yr_high=totals.high,
        changes=changes
        or [ResourceChange(address="aws_s3_bucket.b", change="added", carbon_relevant=False)],
        projections=rows,
        suggestions=[],
        ledger_run_id="r",
        data_origin=origin,  # type: ignore[arg-type]
        price_source=source,  # type: ignore[arg-type]
        price_as_of="2026-12-24" if source in ("aws-price-list", "billing") else "",
    )
    return reporter.gate_comment(result, GATE, FACTORS, 35, 1.0, None, None, None, [])


def test_the_comment_says_when_the_cost_is_known() -> None:
    text = _comment(100.0, -30.0)
    assert "+70 USD/yr (synthetic prices)" in text and "unknown" not in text


def test_the_comment_says_when_the_cost_is_unknown() -> None:
    text = _comment(None, None)
    assert "cost unknown (no price for these resources)" in text
    assert "USD" not in text and "Prices:" not in text
    assert "kgCO2e/yr**" in text  # the carbon figure is still published


def test_a_pull_request_with_nothing_to_price_costs_nothing() -> None:
    text = _comment()
    assert "+0 USD/yr (synthetic prices)" in text or "0 USD/yr (synthetic prices)" in text
    assert "unknown" not in text


def test_a_partial_cost_is_never_shown_as_the_whole() -> None:
    text = _comment(100.0, None, None)
    assert "+100 USD/yr (synthetic prices, unknown for 2 of 3 resources)" in text


def test_the_comment_says_whose_prices_they_are() -> None:
    listed = _comment(100.0, source="aws-price-list")
    assert "+100 USD/yr (AWS list prices of 2026-12-24: on demand, Linux)" in listed
    assert "synthetic prices" not in listed
    own = _comment(100.0, source="billing")
    assert "effective prices in your billing export of 2026-12-24" in own


def test_a_table_starts_after_an_empty_line() -> None:
    lines = _comment(100.0).splitlines()
    assert lines[lines.index(next(x for x in lines if x.startswith("| Resource"))) - 1] == ""


def test_nothing_is_said_of_prices_that_are_not_there() -> None:
    text = _comment(source=None)
    assert "0 USD/yr" in text and "origin)" not in text and "Prices:" not in text


def test_the_comment_says_when_the_grid_was_not_varied() -> None:
    """G18: r5.large in GovCloud has a second processor, and no second value for the grid."""
    after = pj.UnitState("r5.large", 1, "us-gov-east-1", 8760.0)
    here = pj.project("aws_instance.r", None, after, None, FACTORS, GATE)
    text = _comment(extra=[here])
    assert "With the other published values (the processors a type may run on)" in text
    assert "For the grid there is no second value for 1 of 1 change." in text


def test_the_comment_names_each_second_value_with_the_credit_it_asks_for() -> None:
    made = [
        pj.project("x", None, pj.UnitState("m5.large", 1, region, 8760.0), None, FACTORS, GATE)
        for region in ("us-east-1", "eu-west-1")
    ]
    text = _comment(extra=made[:1])
    assert "the grid, from EPA eGRID 2023 by subregion, and the processors" in text
    assert "ranges also with EPA eGRID 2023 by subregion." in text and "CC BY" not in text
    text = _comment(extra=made)
    assert "the grid, from Ember 2025 and EPA eGRID 2023 by subregion, and" in text
    assert "ranges also with Ember 2025 (CC BY 4.0) and EPA eGRID 2023 by subregion." in text
    assert "there is no second value" not in text


def test_storage_carbon_does_not_need_a_price() -> None:

    from emissiongate.agents.diff_collector import Unit
    from emissiongate.orchestrator import gate

    fields = {f.name for f in dataclasses.fields(Unit)}
    known = {
        "address": "aws_ebs_volume.v",
        "tf_type": "aws_ebs_volume",
        "name": "v",
        "group": "aws_ebs_volume.v",
        "region": "eu-west-1",
        "count": 1,
        "storage_gb": 500.0,
        "storage_type": "gp3",
    }
    unit = Unit(**{k: v for k, v in known.items() if k in fields})
    table = synthetic({}, {"gp3": 0.08})
    priced, unpriced = (
        figures.figure(Fact(address="v", kind="storage", after=gate._side(unit)), FACTORS, GATE, p)
        for p in (table, None)
    )
    assert priced.quantified and unpriced.quantified
    assert priced.kg_co2e_yr_after == unpriced.kg_co2e_yr_after > 0
    assert priced.usd_yr_delta == pytest.approx(500 * 0.08 * 12)
    assert unpriced.usd_yr_delta is None


def test_a_row_that_is_not_quantified_makes_the_cost_partial() -> None:
    odd = pj.project(
        "a", SIX, dataclasses.replace(TEN, instance_type="x9.mega"), OBSERVED, FACTORS, GATE, PRICES
    )
    assert "unknown for 1 of 2 resources" in _comment(100.0, extra=[odd])


@pytest.mark.parametrize(
    ("origin", "says"),
    [
        ("synthetic", "Data origin: synthetic."),
        ("customer", "Data origin: customer."),
        (None, "Data origin: not declared."),
    ],
)
def test_the_comment_states_the_declared_data_origin(origin, says) -> None:
    text = _comment(100.0, origin=origin)
    assert says in text and "Synthetic estate" not in text


def test_the_data_origin_has_no_default_and_no_other_value(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("EG_DATA_ORIGIN", raising=False)
    assert load_settings(tmp_path, ci=True).data_origin is None
    monkeypatch.setenv("EG_DATA_ORIGIN", "customer")
    assert load_settings(tmp_path, ci=True).data_origin == "customer"
    monkeypatch.setenv("EG_DATA_ORIGIN", "real")
    with pytest.raises(ValueError, match="EG_DATA_ORIGIN"):
        load_settings(tmp_path, ci=True)
