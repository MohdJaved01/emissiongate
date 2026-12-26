"""Groups of nodes that may run several types (METHODOLOGY §3b): format, ranges, unknowns."""

from __future__ import annotations

import pytest

from emissiongate.core import fleet
from emissiongate.core.factors import Factors
from emissiongate.core.fleet import Fleet, Nodes
from emissiongate.core.prices import synthetic
from emissiongate.core.verdict import totals

GATE = {"assumed_utilisation_band": [0.10, 0.90], "assumed_gpu_utilisation": 0.50}
MIX = Nodes((("m5.large", 4), ("t3.medium", 4), ("g5.xlarge", 1)))


@pytest.fixture(scope="module")
def factors() -> Factors:
    return Factors.load()


@pytest.mark.parametrize(
    "nodes",
    [
        (Nodes((("m5.large", 4),)),),
        (MIX,),
        (Nodes((("r5.large.search", 3),), "data"), Nodes((("t3.small.search", 3),), "masters")),
        (Nodes((("fargate-arm64.256-512", 0),)),),
    ],
)
def test_the_text_reads_back(nodes: tuple) -> None:
    assert fleet.parse(fleet.text(nodes)) == nodes


@pytest.mark.parametrize(
    "value",
    [
        "",
        "4",
        "4*",
        "approved:4*m5.large",
        "m5.large",
        "4*m5.large|",
        "x y:4*m5.large",
        "4*<b>.large",
        "4*a.b.c.d.e",
    ],
)
def test_other_text_is_refused(value: str) -> None:
    assert fleet.parse(value) is None


@pytest.mark.parametrize(
    "value", ["1*m5.large+" * 3000 + "1*m5.large", "-1*m5.large", "4*m5.large\n"], ids=str.__len__
)
def test_long_or_odd_text_is_refused(value: str) -> None:
    assert fleet.parse(value) is None


@pytest.mark.parametrize("other", [MIX.times(3), Nodes((("m7g.large", 4),)), Nodes((), "")])
@pytest.mark.parametrize("turned", [False, True])
def test_the_net_change_is_inside_its_range(factors: Factors, other: Nodes, turned: bool) -> None:
    sides = [
        Fleet((MIX,), "eu-west-1"),
        Fleet((other,), "us-east-1", 4000.0) if other.options else None,
    ]
    p = fleet.project("x", *(sides[::-1] if turned else sides), factors, GATE)
    t = totals([p])
    assert t.low <= t.net <= t.high
    assert p.kg_co2e_yr_after_low <= p.kg_co2e_yr_after <= p.kg_co2e_yr_after_high


def test_a_group_that_keeps_its_list_keeps_its_type(factors: Factors) -> None:
    """Twice as many of whatever runs: never fewer kilograms, though the types differ widely."""
    one, two = Fleet((MIX,), "eu-west-1"), Fleet((MIX.times(2),), "eu-west-1")
    p = fleet.project("x", one, two, factors, GATE)
    assert p.kg_co2e_yr_delta_low > 0
    assert p.kg_co2e_yr_after == pytest.approx(2 * p.kg_co2e_yr_before)


def test_one_type_without_a_figure_leaves_the_whole_unknown(factors: Factors) -> None:
    nodes = Nodes((("m5.large", 1), ("inf2.xlarge", 1)))
    p = fleet.project("x", None, Fleet((nodes,), "eu-west-1"), factors, GATE)
    assert not p.quantified and "accelerator" in str(p.reason)


def test_cost_is_the_mean_price_or_unknown(factors: Factors) -> None:
    nodes = Nodes((("m5.large", 2), ("m5a.large", 2)))
    after = Fleet((nodes,), "eu-west-1", 100.0)
    p = fleet.project(
        "x", None, after, factors, GATE, synthetic({"m5.large": 0.2, "m5a.large": 0.1})
    )
    assert p.usd_yr_delta == pytest.approx(0.15 * 2 * 100)
    p = fleet.project("x", None, after, factors, GATE, synthetic({"m5.large": 0.2}))
    assert p.quantified and p.usd_yr_delta is None


def test_reordering_a_list_changes_nothing(factors: Factors) -> None:
    a = Fleet((Nodes((("m5.large", 2), ("m5a.large", 2))),), "eu-west-1")
    b = Fleet((Nodes((("m5a.large", 2), ("m5.large", 2))),), "eu-west-1")
    t = totals([fleet.project("x", a, b, factors, GATE)])
    assert (t.net, t.low, t.high) == (pytest.approx(0.0), pytest.approx(0.0), pytest.approx(0.0))


DATA = Nodes((("r6g.large.search", 3),), "data")


def test_each_group_has_the_load_of_its_own_types(factors: Factors) -> None:
    """One group's burstable type does not lower the load of the other group."""
    masters = Nodes((("t3.small.search", 3),), "masters")
    p = fleet.project("x", None, Fleet((DATA, masters), "eu-west-1"), factors, GATE)
    assert p.kg_co2e_yr_after == pytest.approx(48.180 + 24.818, abs=2e-3)


def test_a_new_group_beside_one_that_stays(factors: Factors) -> None:
    """The nodes that stay are the same machines, so they add nothing to the range."""
    masters = Nodes((("m6g.large.search", 3),), "masters")
    sides = Fleet((DATA,), "eu-west-1"), Fleet((DATA, masters), "eu-west-1")
    t = totals([fleet.project("x", *sides, factors, GATE)])
    assert t.net == pytest.approx(19.651, abs=1e-3)
    assert (t.low, t.high) == (pytest.approx(10.771, abs=1e-3), pytest.approx(28.530, abs=1e-3))
