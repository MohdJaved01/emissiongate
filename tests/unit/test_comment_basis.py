"""The comment says which load an assumed figure was made with (METHODOLOGY §3b)."""

import pytest

from emissiongate.agents.reporter import basis, describe
from emissiongate.contracts import Projection, ResourceChange
from emissiongate.core.factors import Factors

ASSUMED = Projection(
    address="aws_instance.a",
    basis="assumed",
    kg_co2e_yr_before=0,
    kg_co2e_yr_after=1,
    kwh_yr_delta=1,
    usd_synthetic_yr_delta=None,
    provenance=[],
)


@pytest.mark.parametrize(
    ("before", "after", "says"),
    [
        (None, "m5.large", "CPU 50% (CCF default), GPU 50%; range 10%–90%"),
        (None, "t3.medium", "CPU 20% (burstable baseline, CCF), GPU 50%; range 10%–90%"),
        (None, "t3.nano", "CPU 5% (burstable baseline, CCF), GPU 50%; range 5%–90%"),
        ("t3.medium", "m5.large", "CPU 20% (burstable baseline, CCF), GPU"),  # the present type's
        ("m5.large", "t3.medium", "CPU 50% (CCF default), GPU"),
        ("m5.large", "m6i.large", "90%; processor not rated by CCF, its average is used"),
        ("m5.large", "m5.xlarge", "CPU 50% (CCF default), GPU"),
        (None, "made.up", "CPU 50% (CCF default)"),  # an evaluation file can say anything
    ],
)
def test_the_basis_names_the_load(before: str | None, after: str, says: str) -> None:
    change = ResourceChange(
        address="aws_instance.a",
        change="changed" if before else "added",
        carbon_relevant=True,
        before={"instance_type": before} if before else {},
        after={"instance_type": after},
    )
    text = basis(ASSUMED, change, (0.1, 0.9, 0.5), Factors.load(), 35)
    assert says in text
    assert ("not rated" in text) == (after == "m6i.large")


@pytest.mark.parametrize(
    ("before", "after", "says"),
    [
        (
            {},
            {"instance_type": "db.r5.large", "count": "2"},
            "added: 2 × db.r5.large, eu-west-1, ?",
        ),
        (
            {},
            {"instance_type": "fargate.512-1024", "count": "2"},
            "added: 2 × Fargate 0.5 vCPU 1 GB,",
        ),
        (
            {"instance_type": "fargate.512-1024", "count": "2"},
            {"instance_type": "fargate-arm64.512-1024", "count": "2"},
            "type fargate.512-1024 → fargate-arm64.512-1024",
        ),
        (
            {},
            {"nodes": "4*m5.large|4*m5a.large|4*m6i.large"},
            "4 × m5.large, m5a.large or m6i.large,",
        ),
        ({}, {"nodes": "4*m5.large|2*m5.xlarge"}, "added: 4 × m5.large or 2 × m5.xlarge,"),
        ({}, {"nodes": "|".join(f"1*m5.x{n}" for n in range(9))}, "m5.x2 or 6 other types"),
        (
            {"instance_type": "m5.large", "count": "4"},
            {"nodes": "4*m5.large|4*m5a.large"},
            "changed: 4 × m5.large → 4 × m5.large or m5a.large",
        ),
        (
            {"nodes": "data:3*r5.large.search+masters:3*m5.large.search"},
            {"nodes": "data:5*r5.large.search+masters:3*m5.large.search"},
            "→ 5 × r5.large.search (data) + 3 × m5.large.search (masters)",
        ),
        ({}, {"nodes": "4*<img src=x>"}, "added: (invalid value),"),
        (
            {"instance_type": "m5.large", "count": "8"},
            {"instance_type": "m5.large", "count": "8", "sizes": "several"},
            "changed: the sizes its schedules set",
        ),
        ({"nodes": "4*m5.large|4*m5a.large"}, {}, "removed: 4 × m5.large or m5a.large, eu-west-1"),
    ],
)
def test_what_a_resource_runs_is_described(before: dict, after: dict, says: str) -> None:
    kind = "changed" if before and after else "added" if after else "removed"
    before, after = ({**side, "region": "eu-west-1"} if side else {} for side in (before, after))
    change = ResourceChange(
        address="x", change=kind, carbon_relevant=True, before=before, after=after
    )
    assert says in describe(change)


def test_the_basis_of_several_types_names_their_mean() -> None:
    after = {"nodes": "4*m5.large|4*t3.nano"}
    change = ResourceChange(address="x", change="added", carbon_relevant=True, after=after)
    text = basis(ASSUMED, change, (0.1, 0.9, 0.5), Factors.load(), 35)
    assert "CPU 28% (mean of its types, CCF)" in text and "range 5%–90%" in text
    assert "mean of the types it may run, the range covers each" in text


@pytest.mark.parametrize(
    ("after", "says"),
    [
        ({"nodes": "4*m5.large|4*t3.nano"}, "(several types or groups: telemetry is not used)"),
        (
            {"instance_type": "m5.large", "sizes": "several"},
            "(several sizes: telemetry is not used)",
        ),
        ({"instance_type": "m5.large"}, "(no telemetry)"),
        (
            {"nodes": "data:3*r6g.large.search+masters:3*t3.small.search"},
            "CPU 50% data, 20% masters (CCF default; burstable baseline, CCF)",
        ),
    ],
)
def test_the_basis_says_why_nothing_measured_is_used(after: dict, says: str) -> None:
    change = ResourceChange(address="x", change="added", carbon_relevant=True, after=after)
    assert says in basis(ASSUMED, change, (0.1, 0.9, 0.5), Factors.load(), 35)


def test_a_new_group_does_not_change_the_load_of_the_one_there() -> None:
    change = ResourceChange(
        address="x",
        change="changed",
        carbon_relevant=True,
        before={"instance_type": "r6g.large.search"},
        after={"nodes": "data:3*r6g.large.search+masters:3*t3.small.search"},
    )
    text = basis(ASSUMED, change, (0.1, 0.9, 0.5), Factors.load(), 35)
    assert "CPU 50% data, 20% masters" in text
