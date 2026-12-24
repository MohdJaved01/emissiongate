"""The comment says which load an assumed figure was made with (METHODOLOGY §3b)."""

import pytest

from emissiongate.agents.reporter import basis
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
