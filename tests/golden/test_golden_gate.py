"""Golden values G5–G15, METHODOLOGY §6 (PR gate projections). 3 decimal places."""

import pytest

from emissiongate.core import fleet
from emissiongate.core import projection as pj
from emissiongate.core.factors import Factors
from emissiongate.core.prices import synthetic
from emissiongate.estate.generator import PRICES_USD_PER_HOUR_SYNTHETIC

PRICES = synthetic(PRICES_USD_PER_HOUR_SYNTHETIC)
GATE = {"assumed_utilisation_band": [0.10, 0.90], "assumed_gpu_utilisation": 0.50}


def g(value: float) -> object:
    return pytest.approx(value, abs=5e-4)


@pytest.fixture(scope="module")
def factors() -> Factors:
    return Factors.load()


def test_g5_new_gpu_fleet_is_assumed_with_band(factors: Factors) -> None:
    after = pj.UnitState("g5.2xlarge", 2, "us-east-1", 8760.0)
    p = pj.project("aws_autoscaling_group.gpu_fleet", None, after, None, factors, GATE, PRICES)
    assert p.basis == "assumed"
    assert p.kg_co2e_yr_before == 0.0
    assert p.kg_co2e_yr_after == g(683.517)
    assert p.kg_co2e_yr_after_low == g(263.097)
    assert p.kg_co2e_yr_after_high == g(1103.937)
    assert p.kwh_yr_delta == g(1871.993)


def test_g6_scale_out_holds_work_constant(factors: Factors) -> None:
    before = pj.UnitState("m5.2xlarge", 6, "eu-west-1", 8760.0)
    after = pj.UnitState("m5.2xlarge", 10, "eu-west-1", 8760.0)
    obs = pj.Observed(u_cpu=0.60, u_gpu=None, p95_cpu=0.64)
    p = pj.project("aws_autoscaling_group.legacy_worker", before, after, obs, factors, GATE, PRICES)
    assert p.basis == "observed_projected"
    assert p.kg_co2e_yr_before == g(393.593)
    assert p.kg_co2e_yr_after == g(452.788)
    assert round(p.kg_co2e_yr_after, 3) - round(p.kg_co2e_yr_before, 3) == g(59.195)
    sugg = pj.UnitState("m7g.2xlarge", 10, "eu-west-1", 8760.0)
    head_u = pj.projected_u(before, after, obs)
    s = pj.energy_kg(factors, sugg, head_u)
    assert s.kwh == g(723.185)
    assert s.kg == g(220.571)
    assert round(s.kg, 3) - round(p.kg_co2e_yr_after, 3) == g(-232.217)


def test_g7_region_move_observed(factors: Factors) -> None:
    before = pj.UnitState("c5.2xlarge", 4, "eu-west-2", 730.0)
    after = pj.UnitState("c5.2xlarge", 4, "eu-north-1", 730.0)
    obs = pj.Observed(u_cpu=0.80, u_gpu=None, p95_cpu=0.85)
    p = pj.project("aws_autoscaling_group.nightly_etl", before, after, obs, factors, GATE, PRICES)
    assert p.basis == "observed"
    assert p.kg_co2e_yr_before == g(27.446)
    assert p.kg_co2e_yr_after == g(0.720)
    assert round(p.kg_co2e_yr_after, 3) - round(p.kg_co2e_yr_before, 3) == g(-26.726)


@pytest.mark.parametrize(
    ("instance_type", "kwh", "kg", "low", "high"),
    [
        ("t3.medium", 27.123, 8.273, 6.229, 22.580),  # G8: burstable, at its baseline of 20%
        ("m6i.xlarge", 84.313, 25.716, 12.324, 39.107),  # G9: a processor CCF does not rate
    ],
)
def test_g8_g9_assumed_loads(
    factors: Factors, instance_type: str, kwh: float, kg: float, low: float, high: float
) -> None:
    after = pj.UnitState(instance_type, 1, "eu-west-1", 8760.0)
    p = pj.project("aws_instance.a", None, after, None, factors, GATE)
    assert p.basis == "assumed"
    assert (p.kwh_yr_delta, p.kg_co2e_yr_after) == (g(kwh), g(kg))
    assert (p.kg_co2e_yr_after_low, p.kg_co2e_yr_after_high) == (g(low), g(high))


def test_g10_type_change_nobody_measured_has_one_load(factors: Factors) -> None:
    before, after = (pj.UnitState(t, 1, "eu-west-1", 8760.0) for t in ("m5.large", "t3.large"))
    p = pj.project("aws_instance.a", before, after, None, factors, GATE)
    assert (p.kg_co2e_yr_before, p.kg_co2e_yr_after) == (g(14.283), g(14.404))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("t2.2xlarge", "m5.2xlarge"),
        ("m5.large", "t3.large"),
        ("t3.medium", "t3.large"),
        ("t3.nano", "m6i.large"),
        ("m5.2xlarge", "m5.large"),
    ],
)
def test_the_net_change_is_inside_its_range(factors: Factors, old: str, new: str) -> None:
    before, after = (pj.UnitState(t, 4, "us-east-1", 8760.0) for t in (old, new))
    p = pj.project("aws_instance.a", before, after, None, factors, GATE)
    low = p.kg_co2e_yr_after_low - p.kg_co2e_yr_before_low
    high = p.kg_co2e_yr_after_high - p.kg_co2e_yr_before_high
    assert min(low, high) <= p.kg_co2e_yr_after - p.kg_co2e_yr_before <= max(low, high)


def test_the_band_covers_a_baseline_outside_it(factors: Factors) -> None:
    narrow = GATE | {"assumed_utilisation_band": [0, 0.3]}
    assert pj.assumed_loads(factors, "t3.nano", GATE) == (0.05, 0.05, 0.90)
    assert pj.assumed_loads(factors, "t3.2xlarge", narrow) == (0.0, 0.4, 0.4)


def test_schedule_hours(factors: Factors) -> None:
    assert pj.hours_per_year([]) == 8760.0
    daily = [("0 2 * * *", "Europe/London", 4), ("0 4 * * *", "Europe/London", 0)]
    assert pj.hours_per_year(daily) == g(730.0)
    weekdays = [("0 8 * * MON-FRI", "America/New_York", 4), ("0 20 * * MON-FRI", "x", 0)]
    assert pj.hours_per_year(weekdays) == g(60 * 8760 / 168)


def test_numeric_cron_days_and_bad_recurrences(factors: Factors) -> None:
    numeric = [("0 8 * * 1-5", "x", 4), ("0 20 * * 1-5", "x", 0)]
    assert pj.hours_per_year(numeric) == g(60 * 8760 / 168)
    with pytest.raises(ValueError):
        pj.hours_per_year([("@daily", "x", 4), ("0 20 * * *", "x", 0)])


def test_removed_assumed_resource_has_a_band(factors: Factors) -> None:
    before = pj.UnitState("g5.2xlarge", 2, "us-east-1", 8760.0)
    p = pj.project("aws_autoscaling_group.gpu_fleet", before, None, None, factors, GATE, PRICES)
    assert p.basis == "assumed"
    assert p.kg_co2e_yr_before_low == g(263.097)
    assert p.kg_co2e_yr_before_high == g(1103.937)


def test_removed_resource_is_negative(factors: Factors) -> None:
    before = pj.UnitState("m5.2xlarge", 6, "eu-west-1", 8760.0)
    obs = pj.Observed(u_cpu=0.60, u_gpu=None, p95_cpu=0.64)
    p = pj.project("aws_autoscaling_group.legacy_worker", before, None, obs, factors, GATE, PRICES)
    assert p.kg_co2e_yr_after == 0.0
    assert p.kg_co2e_yr_before == g(393.593)


def test_unknown_type_is_not_quantified(factors: Factors) -> None:
    after = pj.UnitState("x9.mega", 1, "us-east-1", 8760.0)
    p = pj.project("aws_instance.mystery", None, after, None, factors, GATE, PRICES)
    assert p.quantified is False
    assert "x9.mega" in (p.reason or "")


def test_missing_price_is_never_a_silent_zero(factors: Factors) -> None:
    after = pj.UnitState("g5.2xlarge", 2, "us-east-1", 8760.0)
    p = pj.project("aws_autoscaling_group.gpu_fleet", None, after, None, factors, GATE, None)
    assert p.usd_yr_delta is None  # unknown and said so (ADR-0029), never 0.0
    assert p.quantified and p.kg_co2e_yr_after == pytest.approx(683.517, abs=5e-4)


@pytest.mark.parametrize(
    ("on", "off", "weekly_hours"),
    [
        ("0 8 * * 1", "0 20 * * 5", 108),  # Monday 08:00 to Friday 20:00
        ("0 20 * * 1-5", "0 6 * * 1-5", 98),  # 4 nights of 10 hours, and Friday to Monday: 58
        ("0 20 * * *", "0 6 * * *", 70),
        ("0 8 * * 1-5", "0 20 * * *", 60),  # switching off when already off changes nothing
        ("30 8 * * SAT,SUN", "0 9 * * 0,6", 1),
        ("0 22 * * 0", "0 2 * * 1", 4),  # across the end of the week
        ("0 8 * * 0-7", "0 20 * * 0-7", 84),  # Sunday to Sunday is every day
        ("0 8 * * 0-6", "0 20 * * 1-7", 84),
    ],
)
def test_schedule_hours_follow_the_week(on: str, off: str, weekly_hours: float) -> None:
    hours = pj.hours_per_year([(on, "x", 4), (off, "x", 0)])
    assert hours == g(weekly_hours * 8760 / 168)


@pytest.mark.parametrize(
    "schedules",
    [
        [("0 8 1 * *", "x", 4), ("0 20 1 * *", "x", 0)],  # once a month
        [("0 8 * 6 *", "x", 4), ("0 20 * 6 *", "x", 0)],
        [("0 8 * * *", "x", 4)],  # on, and never off
        [("0 20 * * *", "x", 0)],
        [("0 8 * * *", "x", 4), ("0 8 * * *", "x", 0)],
        [("0 8 * * *", "x", 4), ("0 12 * * *", "x", 2), ("0 20 * * *", "x", 0)],
        [("0 25 * * *", "x", 4), ("0 20 * * *", "x", 0)],
        [("60 8 * * *", "x", 4), ("0 20 * * *", "x", 0)],
    ],
)
def test_a_schedule_without_a_known_week_has_no_hours(schedules: list) -> None:
    with pytest.raises(ValueError):
        pj.hours_per_year(schedules)


# --- G11 to G15: more than one kind of machine (core/fleet.py) ----


def _fleet(*groups: tuple, region: str = "eu-west-1", hours: float = 8760.0) -> fleet.Fleet:
    return fleet.Fleet(tuple(fleet.Nodes(o, role) for role, o in groups), region, hours)


MIX = ("", (("m5.large", 2), ("m5a.large", 2), ("m6i.large", 2)))


def test_g11_mixed_types_are_the_mean_of_what_may_run(factors: Factors) -> None:
    p = fleet.project("x", None, _fleet(MIX), factors, GATE)
    assert p.quantified and p.basis == "assumed"
    assert p.kg_co2e_yr_after == g(25.069)
    assert (p.kg_co2e_yr_after_low, p.kg_co2e_yr_after_high) == (g(11.633), g(45.500))
    assert (p.kg_co2e_yr_delta_low, p.kg_co2e_yr_delta_high) == (g(11.633), g(45.500))


def test_g11_from_one_type_to_a_mix_ranges_over_every_pair(factors: Factors) -> None:
    before = _fleet(("", (("m5.large", 2),)))
    p = fleet.project("x", before, _fleet(MIX), factors, GATE)
    assert p.kg_co2e_yr_before == g(28.566)
    assert p.kg_co2e_yr_after - p.kg_co2e_yr_before == g(-3.4974)
    assert (p.kg_co2e_yr_delta_low, p.kg_co2e_yr_delta_high) == (g(-16.0844), g(0.8006))


def test_g12_a_standby_is_a_second_instance(factors: Factors) -> None:
    before = pj.UnitState("db.r5.large", 1, "eu-west-1", 8760.0)
    after = pj.UnitState("db.r5.large", 2, "eu-west-1", 8760.0)
    p = pj.project("x", before, after, None, factors, GATE)
    assert p.kg_co2e_yr_after - p.kg_co2e_yr_before == g(23.8536)


def test_g13_fargate_tasks_at_the_average_processor(factors: Factors) -> None:
    after = pj.UnitState("fargate.1024-8192", 2, "eu-west-1", 8760.0)
    p = pj.project("x", None, after, None, factors, GATE)
    assert p.kg_co2e_yr_after == g(22.368)
    assert (p.kg_co2e_yr_after_low, p.kg_co2e_yr_after_high) == (g(15.672), g(29.063))


def test_g14_a_warehouse_and_a_search_domain(factors: Factors) -> None:
    warehouse = pj.UnitState("ra3.xlplus", 2, "eu-west-1", 8760.0)
    p = pj.project("x", None, warehouse, None, factors, GATE)
    assert p.kg_co2e_yr_after == g(89.471)
    domain = _fleet(("data", (("r6g.large.search", 3),)), ("masters", (("m6g.large.search", 3),)))
    q = fleet.project("x", None, domain, factors, GATE)
    assert q.kg_co2e_yr_after == g(67.831)


def test_g15_a_week_with_three_sizes() -> None:
    """Weekdays: 4 from 08:00, 2 from 18:00, none from 22:00: 240 instance hours, 60 x 4."""
    week = [("0 8 * * 1-5", "x", 4), ("0 18 * * 1-5", "x", 2), ("0 22 * * 1-5", "x", 0)]
    assert pj.weekly_size(week) == (4, g(60 * 8760 / 168))
    assert pj.weekly_size([("0 8 * * MON", "x", 3)]) == (3, 8760.0)  # nothing ever undoes it
    assert pj.weekly_size([("0 8 * * MON", "x", 0)]) == (0, 8760.0)
    on_off = [("0 8 * * 1-5", "x", 4), ("0 20 * * 1-5", "x", 0)]
    assert pj.weekly_size(on_off) == (4, g(pj.hours_per_year(on_off)))
    with pytest.raises(ValueError, match="same time"):
        pj.weekly_size([("0 8 * * 1-5", "x", 4), ("0 8 * * MON", "x", 1)])


def test_a_standby_takes_no_work_from_a_measured_database(factors: Factors) -> None:
    """§3b: the standby has the same load, so the energy doubles; removing it halves it."""
    obs = pj.Observed(u_cpu=0.40, u_gpu=None, p95_cpu=0.50)
    alone = pj.UnitState("db.r5.large", 1, "eu-west-1", 8760.0)
    pair = pj.UnitState("db.r5.large", 2, "eu-west-1", 8760.0, copies=2)
    for sides, kg in (((alone, pair), (21.773, 43.547)), ((pair, alone), (43.547, 21.773))):
        p = pj.project("x", *sides, obs, factors, GATE)
        assert (p.kg_co2e_yr_before, p.kg_co2e_yr_after) == (
            pytest.approx(kg[0], abs=2e-3),
            pytest.approx(kg[1], abs=2e-3),
        )
