"""How far the published values behind one figure are apart (METHODOLOGY §3c, ADR-0042)."""

from __future__ import annotations

import pytest

from emissiongate.core import fleet, uncertainty
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors

GATE = {"assumed_utilisation_band": [0.10, 0.90], "assumed_gpu_utilisation": 0.50}


def g(value: float) -> object:
    return pytest.approx(value, abs=5e-4)


@pytest.fixture(scope="module")
def factors() -> Factors:
    return Factors.load()


def span(p: object) -> tuple[float, float]:
    return p.kg_co2e_yr_factors_low, p.kg_co2e_yr_factors_high  # type: ignore[attr-defined]


def test_g16_a_measured_change_has_the_range_of_two_grid_figures(factors: Factors) -> None:
    """m5.2xlarge has one rated processor in the file or more; Ireland is 305 in CCF, 261.386 in
    Ember for 2025. 59.1945 x 261.386 / 305 = 50.7300."""
    before, after = (pj.UnitState("m5.2xlarge", n, "eu-west-1", 8760.0) for n in (6, 10))
    obs = pj.Observed(u_cpu=0.60, u_gpu=None, p95_cpu=0.64)
    p = pj.project("x", before, after, obs, factors, GATE)
    assert factors.instance("m5.2xlarge").value.processors == ("Skylake",)
    assert span(p) == (g(50.7300), g(59.1945))
    assert {x.source for x in p.provenance} == {"ccf@f584c54", "ember@2025"}


def test_g17_an_unrated_processor_ranges_over_the_rated_ones(factors: Factors) -> None:
    """m6i.xlarge, 4 vCPU at 0.50: from 1.08 W (AMD EPYC 2nd Gen) to 6.32 W (EPYC 5th Gen) a vCPU,
    where the figure uses CCF's average, 2.12. 4 x 1.135 x 8.76 = 39.7704 kWh a year for 1 W."""
    p = pj.project(
        "x", None, pj.UnitState("m6i.xlarge", 1, "eu-west-1", 8760.0), None, factors, GATE
    )
    assert p.kg_co2e_yr_after == g(25.716)
    assert span(p) == (g(39.7704 * 1.08 * 0.261386), g(39.7704 * 6.32 * 0.305))


def test_g18_several_processors_range_over_each(factors: Factors) -> None:
    """r5.large, 2 vCPU at 0.50, in a US region, for which there is no second grid figure: Cascade
    Lake 2.375 W and Skylake 2.355 W a vCPU, and 8 GiB more memory than is in those watts."""
    spec = factors.instance("r5.large").value
    if spec.processors != ("Cascade Lake", "Skylake"):
        pytest.fail(f"pick another type: {spec.processors}")
    p = pj.project("x", None, pj.UnitState("r5.large", 1, "us-east-1", 8760.0), None, factors, GATE)
    kg = [(2 * w + 8 * 0.392) * 1.135 * 8.76 * 0.3651278 for w in (2.355, 2.375)]
    assert span(p) == (g(kg[0]), g(kg[1]))
    assert {x.source for x in p.provenance} == {"ccf@f584c54"}


def test_one_rated_processor_and_one_grid_figure_leave_nothing_to_compare(factors: Factors) -> None:
    after = pj.UnitState("g5.2xlarge", 2, "us-east-1", 8760.0)
    p = pj.project("x", None, after, None, factors, GATE)
    assert span(p) == (p.kg_co2e_yr_after, p.kg_co2e_yr_after)


def test_the_same_machine_before_and_after_is_one_unknown(factors: Factors) -> None:
    """Which processor it runs on is not known, but it is not another one because of the change."""
    before, after = (pj.UnitState("m6i.large", n, "us-east-1", 8760.0) for n in (2, 3))
    p = pj.project("x", before, after, None, factors, GATE)
    assert 0 < p.kg_co2e_yr_factors_low < p.kg_co2e_yr_factors_high
    # Another type may run on another processor, so there the two sides vary on their own.
    arm = pj.UnitState("m7g.large", 2, "us-east-1", 8760.0)
    q = pj.project("x", before, arm, None, factors, GATE)
    assert q.kg_co2e_yr_factors_low < 0
    assert q.kg_co2e_yr_factors_low == g(q.kg_co2e_yr_after - _most(factors, before))


def _most(factors: Factors, state: pj.UnitState) -> float:
    watts = max(lo + 0.5 * (hi - lo) for lo, hi in factors.cpu_options(state.instance_type).value)
    intensity = factors.region_g_per_kwh(state.region).value
    return state.count * 2 * watts * 1.135 * 8.76 * intensity / 1000


def test_both_sides_of_a_move_come_from_one_source(factors: Factors) -> None:
    """Dublin to Stockholm: 305 and 8 in CCF, 261.386 and 35.579 in Ember. Never 305 and 35.579."""
    before, after = (pj.UnitState("m5.2xlarge", 1, r, 8760.0) for r in ("eu-west-1", "eu-north-1"))
    p = pj.project("x", before, after, None, factors, GATE)
    kwh = p.kg_co2e_yr_before / 0.305
    assert span(p) == (g(-kwh * 0.297), g(-kwh * (0.261386 - 0.035579)))
    # Virginia has one figure, so the move there has one too.
    q = pj.project(
        "x", before, pj.UnitState("m5.2xlarge", 1, "us-east-1", 8760.0), None, factors, GATE
    )
    assert span(q) == (g(kwh * 0.0601278), g(kwh * 0.0601278))


@pytest.mark.parametrize("old", [None, "m5.large", "m6i.large", "m5a.large"])
@pytest.mark.parametrize("region", ["eu-central-2", "us-west-2", "me-south-1"])
def test_a_group_of_several_types_has_a_range_that_holds_its_figure(
    factors: Factors, old: str | None, region: str
) -> None:
    mix = fleet.Fleet((fleet.Nodes((("m5.large", 2), ("m5a.large", 2), ("m6i.large", 2))),), region)
    before = fleet.Fleet((fleet.Nodes(((old, 2),)),), region) if old else None
    p = fleet.project("x", before, mix, factors, GATE)
    assert p.kg_co2e_yr_factors_low < p.kg_co2e_yr_after - p.kg_co2e_yr_before
    assert p.kg_co2e_yr_after - p.kg_co2e_yr_before < p.kg_co2e_yr_factors_high
    same = fleet.project("x", mix, mix, factors, GATE)
    assert span(same) == (0.0, 0.0)


def test_the_two_engines_agree_on_one_type(factors: Factors) -> None:
    for t in ("m5.large", "m6i.large", "r5.large"):
        one = pj.project("x", None, pj.UnitState(t, 3, "eu-west-2", 8760.0), None, factors, GATE)
        nodes = fleet.Fleet((fleet.Nodes(((t, 3),)),), "eu-west-2")
        many = fleet.project("x", None, nodes, factors, GATE)
        assert span(one) == pytest.approx(span(many))


def test_a_volume_has_the_range_of_the_grid(factors: Factors) -> None:
    assert uncertainty.of_kwh(factors, 0.0, None, 100.0, "eu-west-2") == (g(21.8001), g(30.5))
    assert uncertainty.of_kwh(factors, 100.0, "us-east-1", 50.0, "us-east-1") == (
        g(-18.25639),
        g(-18.25639),
    )


def test_apple_silicon_is_no_bound_for_a_processor_nobody_rated(factors: Factors) -> None:
    """CCF's watts for it are a whole machine's (ADR-0036)."""
    assert max(hi for _, hi in factors.cpu_options("m6i.large").value) == 8.96


def test_two_unknown_processors_are_not_one() -> None:
    """CCF says "Unknown" for i3 and for m6i. A change of size within a family stays one unknown."""
    factors = Factors.load()

    def width(before: str, after: str) -> tuple[float, float, float]:
        sides = [[uncertainty.Load(t, 1, 8760.0, 0.5, None)] for t in (before, after)]
        ranges = uncertainty.of_load(factors, [tuple(sides)], "us-east-1", "us-east-1")
        states = [pj.UnitState(t, 1, "us-east-1", 8760.0) for t in (before, after)]
        kg = [pj.energy_kg(factors, s, 0.5).kg for s in states]
        return kg[1] - kg[0], *uncertainty.around(kg[1] - kg[0], ranges)

    change, low, high = width("i3.xlarge", "m6i.xlarge")
    assert change == pytest.approx(-19.923, abs=5e-4)
    assert low < -90 and high > 50  # it was "no other value"
    change, low, high = width("m6i.large", "m6i.xlarge")
    assert 0 < low < change < high  # the same processor on both sides, whichever it is
