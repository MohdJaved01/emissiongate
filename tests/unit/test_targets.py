"""Which instance types a change may propose (ADR-0036)."""

import pytest

from emissiongate.core import targets
from emissiongate.core.factors import Factors


@pytest.fixture(scope="module")
def factors() -> Factors:
    return Factors.load()


@pytest.mark.parametrize(
    ("name", "arm"),
    [
        ("m5.2xlarge", "m7g.2xlarge"),
        ("m6i.large", "m7g.large"),
        ("m7i-flex.large", "m7g.large"),
        ("c5a.4xlarge", "c7g.4xlarge"),
        ("r6i.xlarge", "r7g.xlarge"),
        ("t3.micro", "t4g.micro"),
        ("m4.10xlarge", None),  # no such size
        ("c5.large", "c7g.large"),
        ("m5d.large", None),  # local disk
        ("m5zn.large", None),
        ("t2.micro", None),  # one vCPU there, two here
        ("m7g.large", None),
        ("g5.2xlarge", None),
        ("db.r5.large", None),
        ("mac1.metal", None),
        ("m5.metal", None),
    ],
)
def test_graviton_equivalent(factors: Factors, name: str, arm: str | None) -> None:
    assert targets.graviton_equivalent(factors, factors.instance(name).value) == arm


@pytest.mark.parametrize(
    ("name", "smaller"),
    [
        ("m5.2xlarge", ["m5.large", "m5.xlarge"]),
        ("m5.24xlarge", ["m5.8xlarge", "m5.12xlarge", "m5.16xlarge"]),  # a quarter at least
        ("db.r5.4xlarge", ["db.r5.xlarge", "db.r5.2xlarge"]),
        ("db.r6i.2xlarge", ["db.r6i.large", "db.r6i.xlarge"]),
        ("m7i-flex.xlarge", ["m7i-flex.large"]),
        ("m5.metal", []),  # chosen for the machine itself
        ("i3.4xlarge", []),  # these lose local disks too
        ("d2.8xlarge", []),
        ("m5d.4xlarge", []),
        ("db.r5d.4xlarge", []),
        ("m3.2xlarge", []),
        ("g5.4xlarge", []),
        ("m5.large", []),
        ("t3.2xlarge", []),  # credits limit the load, not the size
        ("db.t3.2xlarge", []),
    ],
)
def test_smaller_sizes(factors: Factors, name: str, smaller: list[str]) -> None:
    found = targets.smaller_sizes(factors, factors.instance(name).value)
    assert [s.instance_type for s in found] == smaller
