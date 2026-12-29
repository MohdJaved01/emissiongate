"""When a group may be switched off, and what that saves (METHODOLOGY §3). Numbers by hand."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from emissiongate.contracts import Resource, Utilisation
from emissiongate.core import interventions as iv
from emissiongate.core.factors import Factors
from emissiongate.core.utilisation import summarise

WEEKS = 5
BERLIN = "eu-central-1"
THRESHOLDS = {
    "schedule_max_active_share": 0.5,
    "weekly_pattern_min_regularity": 0.8,
    "schedule_min_mask_coverage": 0.95,
}


def _week(
    at_work: int, else_: int, start: str = "2026-08-31T00:00:00+00:00", zone: str = "UTC"
) -> Utilisation:
    """`at_work` instances from 08 to 18 on weekdays in `zone`, `else_` in the other hours."""
    begin = datetime.fromisoformat(start)
    local = [(begin + timedelta(hours=h)).astimezone(ZoneInfo(zone)) for h in range(WEEKS * 168)]
    busy = [t.weekday() < 5 and 8 <= t.hour < 18 for t in local]
    running = [at_work if b else else_ for b in busy]
    cpu = [None if n == 0 else 0.4 if b else 0.02 for b, n in zip(busy, running, strict=True)]
    return summarise("web", begin, running, cpu, None, None, 35, 500, 0.1, zone)


def _facts(util: Utilisation, hours_a_week: float, region: str = "eu-west-1") -> iv.ResourceFacts:
    r = Resource(
        resource_id="web", kind="ec2_asg", region=region, instance_type="m5.2xlarge", tags={}
    )
    return iv.ResourceFacts(r, util, hours_a_week * 8760 / 168)


def test_only_what_runs_outside_the_hours_is_saved(factors: Factors) -> None:
    """10 instances for 50 hours and 2 for the other 118: 500 + 236 a week, and only the 236 go.
    236 x 8760 / 168 = 12,305.7 instance-hours a year at 2% load: 75.958 kWh, 23.167 kg."""
    facts = _facts(_week(10, 2), 736)
    assert iv.schedule_eligible(facts, THRESHOLDS) == (True, "")
    assert facts.util.mask_instances == 10
    params = {"on_cron": "0 8 * * MON-FRI", "off_cron": "0 18 * * MON-FRI", "min_on": "10"}
    found = iv.value_schedule(facts, factors, None, params)
    assert found.kwh_saved_yr == pytest.approx(75.958, abs=1e-3)
    assert found.kg_co2e_saved_yr == pytest.approx(23.167, abs=1e-3)


def test_a_group_that_is_off_already_gets_no_schedule() -> None:
    ok, why = iv.schedule_eligible(_facts(_week(10, 0), 500), THRESHOLDS)
    assert not ok and "off outside its active hours already" in why


def test_a_group_that_scales_at_work_gets_no_schedule() -> None:
    """The fix sets one size: the peak, all day. That can cost more than the nights save."""
    begin = datetime.fromisoformat("2026-08-31T00:00:00+00:00")
    times = [begin + timedelta(hours=h) for h in range(WEEKS * 168)]
    busy = [t.weekday() < 5 and 8 <= t.hour < 18 for t in times]
    running = [40 if b and t.hour == 12 else 4 for b, t in zip(busy, times, strict=True)]
    cpu = [0.4 if b else 0.02 for b in busy]
    util = summarise("web", begin, running, cpu, None, None, 35, 500, 0.1)
    ok, why = iv.schedule_eligible(_facts(util, 900), THRESHOLDS)
    assert not ok and "varies" in why


@pytest.mark.parametrize("start", ["2026-08-31T00:00:00+00:00", "2026-08-31T02:00:00+02:00"])
def test_the_hours_are_those_of_the_place_however_the_time_is_written(start: str) -> None:
    shape = iv.schedule_shape(_week(10, 2, start, "Europe/Berlin"), BERLIN)
    assert shape and (shape.on_hour, shape.off_hour, shape.time_zone) == (8, 18, "Europe/Berlin")


def test_a_change_of_the_clock_in_the_window_moves_nothing() -> None:
    """Summer time ended on 25 October 2026. In UTC the last week is an hour later."""
    util = _week(10, 2, "2026-09-28T00:00:00+00:00", "Europe/Berlin")
    shape = iv.schedule_shape(util, BERLIN)
    assert shape and (shape.on_hour, shape.off_hour) == (8, 18)
    assert util.weekly_regularity == 1.0


def test_a_zone_with_half_an_hour_never_cuts_an_active_hour() -> None:
    """An hour of the data is half in each of two hours in Mumbai, so both stay on."""
    begin = datetime.fromisoformat("2026-08-31T00:00:00+00:00")
    times = [begin + timedelta(hours=h) for h in range(WEEKS * 168)]
    cpu = [0.4 if 3 <= t.hour < 9 else 0.02 for t in times]  # 08:30 to 14:30 there
    util = summarise("web", begin, [2] * len(cpu), cpu, None, None, 35, 500, 0.1, "Asia/Kolkata")
    shape = iv.schedule_shape(util, "ap-south-1")
    assert shape and (shape.on_hour, shape.off_hour) == (8, 15)


def test_hours_without_a_value_are_no_evidence() -> None:
    begin = datetime.fromisoformat("2026-08-31T00:00:00+00:00")
    n = WEEKS * 168
    one = summarise("web", begin, [2] * n, [0.05, *[None] * (n - 1)], None, None, 35, 500, 0.1)
    assert (one.sufficient, one.datapoints) == (False, 1)
    # 600 known hours are enough, and the others count as busy.
    some = summarise(
        "web", begin, [2] * n, [0.01] * 600 + [None] * (n - 600), None, None, 35, 500, 0.1
    )
    assert some.sufficient and some.active_hour_share == pytest.approx((n - 600) / n)


def test_one_that_never_ran_has_a_figure_of_zero(factors: Factors) -> None:
    begin = datetime.fromisoformat("2026-08-31T00:00:00+00:00")
    n = WEEKS * 168
    util = summarise("web", begin, [0] * n, [None] * n, None, None, 35, 500, 0.1)
    assert iv.footprint(_facts(util, 0), factors).kg_co2e_yr == 0.0


@pytest.mark.parametrize(
    ("up", "down"),
    [
        ("0 2 * * 1-5", "0 4 * * 1-5"),
        ("0 2 * * MON-FRI", "0 4 * * MON-FRI"),
        ("*/30 2 * * *", "0 4 * * *"),
        ("0 23 * * *", "0 1 * * *"),
    ],
)
def test_only_a_plain_daily_job_is_moved(up: str, down: str) -> None:
    """The new time has no weekday, so a job of weekdays would run on Sundays as well."""
    facts = _facts(_week(4, 0), 100, "eu-west-2")
    facts.meta["schedules"] = {"up": up, "down": down, "time_zone": "Europe/London"}
    now = datetime.fromisoformat("2026-10-05T00:00:00+00:00")
    assert iv.time_shift_options(facts, None, "00:00-06:00", now) == ([], {}, "")  # type: ignore[arg-type]
