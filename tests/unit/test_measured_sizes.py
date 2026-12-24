"""A measured load says nothing about a group that has several sizes over the week (§3b)."""

from __future__ import annotations

import pytest

from emissiongate.agents.diff_collector import Unit

MONDAY, FRIDAY, SUNDAY = "0 8 * * 1", "0 20 * * 5", "0 8 * * 0"


@pytest.mark.parametrize(
    ("schedules", "several"),
    [
        ((), False),
        (((MONDAY, "Etc/UTC", 4), (FRIDAY, "Etc/UTC", 0)), False),  # on and off: one size
        (((MONDAY, "Etc/UTC", 8), (FRIDAY, "Etc/UTC", 4)), True),
        (((MONDAY, "Etc/UTC", 8), (FRIDAY, "Etc/UTC", 4), (SUNDAY, "Etc/UTC", 0)), True),
    ],
)
def test_several_sizes(schedules: tuple, several: bool) -> None:
    group = "aws_autoscaling_group.web"
    unit = Unit(group, "aws_autoscaling_group", "web", "eu-west-1", group, "", schedules=schedules)
    assert unit.several_sizes is several
    assert unit.attrs().get("sizes") == ("several" if several else None)
