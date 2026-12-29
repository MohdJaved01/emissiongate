"""The sweep's savings with the customer's own prices, or with none (ADR-0067). Made-up prices."""

from __future__ import annotations

import pytest

from emissiongate.contracts import Resource, Utilisation
from emissiongate.core import interventions as iv
from emissiongate.core.factors import Factors
from emissiongate.core.prices import Prices, synthetic
from emissiongate.core.ranking import rank

HERE = "eu-west-1"


def _facts(kind: str = "ec2_asg", itype: str = "m5.2xlarge", hours: float = 1000.0):
    r = Resource(resource_id="web", kind=kind, region=HERE, instance_type=itype, tags={})
    u = Utilisation(
        resource_id="web", window_days=35, datapoints=840, sufficient=True, cpu_avg=0.1,
        cpu_p95=0.1, cpu_avg_off_mask=0.02,
    )  # fmt: skip
    return iv.ResourceFacts(resource=r, util=u, instance_hours_yr=hours)


def _prices(**per_hour: float) -> Prices:
    table = {k.replace("_", "."): v for k, v in per_hour.items()}
    return Prices(source="billing", instance_usd_per_hour={HERE: table})


def test_the_saving_is_the_difference_of_the_regions_prices(factors: Factors) -> None:
    prices = _prices(m5_2xlarge=0.5, m5_xlarge=0.25)
    found = iv.value_rightsize(_facts(), factors, prices, "m5.xlarge")
    assert found.usd_saved_yr == pytest.approx(250.0)  # (0.50 - 0.25) x 1000 hours


@pytest.mark.parametrize(
    "prices",
    [
        None,
        _prices(m5_2xlarge=0.5),
        Prices(source="billing", instance_usd_per_hour={"us-east-1": {"m5.xlarge": 0.1}}),
    ],
    ids=["no file", "the new type has no price", "another region"],
)
def test_without_a_price_the_cost_is_unknown_and_the_carbon_is_not(
    factors: Factors, prices: Prices | None
) -> None:
    priced = _prices(m5_2xlarge=0.5, m5_xlarge=0.25)
    known = iv.value_rightsize(_facts(), factors, priced, "m5.xlarge")
    found = iv.value_rightsize(_facts(), factors, prices, "m5.xlarge")
    assert found.usd_saved_yr is None
    assert found.kg_co2e_saved_yr == known.kg_co2e_saved_yr > 0


def test_a_type_that_the_price_list_of_the_region_lacks_is_not_offered(factors: Factors) -> None:
    """AWS's list has every type of a region. A bill has only what is used, so it says nothing.
    m5.2xlarge at 10% p95 has 8 vCPU: 2 would be at 40%, under the limit of 60%."""
    used = _prices(m5_2xlarge=0.5)
    for prices in (None, used):
        assert iv.rightsize_options(_facts(), factors, prices, 0.6)[0] == "m5.large"
        assert iv.graviton_options(_facts(), factors, prices) == ["m7g.2xlarge"]
    listed = _prices(m5_2xlarge=0.5, m5_xlarge=0.25).model_copy(update={"source": "aws-price-list"})
    assert iv.rightsize_options(_facts(), factors, listed, 0.6) == ["m5.xlarge"]
    assert iv.graviton_options(_facts(), factors, listed) == []


def test_a_list_says_nothing_of_what_is_not_in_it(factors: Factors) -> None:
    """AWS's list is of EC2, so not of databases, and a region that was not given is not in it."""
    listed = _prices(m5_2xlarge=0.5).model_copy(update={"source": "aws-price-list"})
    db = _facts("rds", "db.r5.2xlarge")
    assert iv.rightsize_options(db, factors, listed, 0.6) == ["db.r5.large", "db.r5.xlarge"]
    there = Prices(source="aws-price-list", instance_usd_per_hour={"us-east-1": {"m5.large": 1.0}})
    assert iv.rightsize_options(_facts(), factors, there, 0.6)[0] == "m5.large"


def test_a_schedule_saves_the_price_of_the_hours_that_go(factors: Factors) -> None:
    params = {
        "on_cron": "0 8 * * MON-FRI", "off_cron": "0 20 * * MON-FRI",
        "time_zone": "Europe/Dublin", "min_on": "1",
    }  # fmt: skip
    found = iv.value_schedule(_facts(hours=8760.0), factors, _prices(m5_2xlarge=0.5), params)
    assert found.usd_saved_yr == pytest.approx(0.5 * 8760 * (168 - 60) / 168)
    assert iv.value_schedule(_facts(), factors, None, params).usd_saved_yr is None


def test_an_unknown_cost_has_no_rank_by_cost(factors: Factors) -> None:
    some = _prices(m5_2xlarge=0.5, m5_xlarge=0.25)
    a = iv.value_rightsize(_facts(), factors, some, "m5.xlarge")
    b = iv.value_graviton(_facts(), factors, some, "m7g.2xlarge")
    ranks = rank([b, a])
    assert (b.usd_saved_yr, ranks["web:graviton"][1], ranks["web:rightsize"][1]) == (None, None, 1)


def test_the_demos_prices_are_for_every_region(factors: Factors) -> None:
    prices = synthetic({"m5.2xlarge": 0.4, "m5.xlarge": 0.2})
    found = iv.value_rightsize(_facts(), factors, prices, "m5.xlarge")
    assert found.usd_saved_yr == pytest.approx(200.0)
