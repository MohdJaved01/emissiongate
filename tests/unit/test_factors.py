import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from emissiongate.core.factors import (
    FACTORS_FILE,
    FactorNotFound,
    Factors,
    default_factors_dir,
)
from emissiongate.core.regions import REGION_TIME_ZONES

ESTATE_TYPES = [
    "g5.2xlarge",
    "m5.large",
    "m5.2xlarge",
    "db.r5.4xlarge",
    "c5.2xlarge",
    "m7g.xlarge",
    "c5.4xlarge",
]


@pytest.fixture(scope="module")
def factors() -> Factors:
    return Factors.load()


@pytest.mark.parametrize("instance_type", ESTATE_TYPES)
def test_every_estate_instance_type_resolves(factors: Factors, instance_type: str) -> None:
    sourced = factors.instance(instance_type)
    assert sourced.value.vcpu > 0
    assert sourced.provenance.source == "ccf@f584c54"
    assert sourced.provenance.version.startswith("f584c549")
    assert sourced.provenance.tier == "vendored"


def test_g5_2xlarge_shape(factors: Factors) -> None:
    spec = factors.instance("g5.2xlarge").value
    assert (spec.vcpu, spec.memory_gib, spec.gpu, spec.gpu_count) == (8, 32, "Nvidia A10G", 1)
    assert (spec.min_watts_per_vcpu, spec.max_watts_per_vcpu) == (0.47, 1.69)
    assert (spec.gpu_min_watts, spec.gpu_max_watts) == (18.0, 153.0)
    assert spec.arch == "x86_64"


def test_multi_processor_instance_averages_watts(factors: Factors) -> None:
    spec = factors.instance("db.r5.4xlarge").value
    assert len(spec.processors) == 2
    assert spec.min_watts_per_vcpu == pytest.approx(0.65)
    assert spec.max_watts_per_vcpu == pytest.approx(4.08)


def test_graviton_is_arm(factors: Factors) -> None:
    assert factors.instance("m7g.2xlarge").value.arch == "arm64"
    assert factors.instance("m5.2xlarge").value.arch == "x86_64"


def test_unknown_instance_type_raises(factors: Factors) -> None:
    with pytest.raises(FactorNotFound):
        factors.instance("x9z.mega")


@pytest.mark.parametrize("region", ["mars-north-1", "unknown"])
def test_unknown_region_raises(factors: Factors, region: str) -> None:
    with pytest.raises(FactorNotFound):
        factors.region_g_per_kwh(region)


def test_region_is_annual_tier(factors: Factors) -> None:
    sourced = factors.region_g_per_kwh("us-east-1")
    assert sourced.value == pytest.approx(365.1278)
    assert sourced.provenance.tier == "annual"
    assert factors.region_g_per_kwh("eu-north-1").value == 8.0


def test_constants(factors: Factors) -> None:
    assert factors.pue().value == 1.135
    assert factors.replication("S3").value == 6
    assert factors.replication("EC2_EBS_VOLUME").value == 2
    with pytest.raises(FactorNotFound):
        factors.constant("made_up")


# ---- every type CCF knows (ADR-0036) ------------------------------------------------------------

FIRST = Path(__file__).parent.parent / "fixtures" / "factors" / "ccf_aws_f584c54.json"
SHIPPED = default_factors_dir() / FACTORS_FILE


def test_the_shipped_file_has_the_values_of_the_first_extraction() -> None:
    """Same commit, more types: every value that figures were made with before stays as it was."""
    first, now = (json.loads(f.read_text(encoding="utf-8")) for f in (FIRST, SHIPPED))
    for part in ("constants", "replication_factors", "processors", "regions"):
        assert now[part] == first[part]
    assert now["_provenance"]["commit"] == first["_provenance"]["commit"]
    for name, old in first["instance_types"].items():
        assert now["instance_types"][name.removeprefix("db.")] == {
            k: v for k, v in old.items() if k != "note"
        }


def test_every_listed_type_has_figures(factors: Factors) -> None:
    names = factors.instance_types()
    assert len(names) > 1400
    for name in names:
        spec = factors.instance(name).value
        assert 0 < spec.min_watts_per_vcpu < spec.max_watts_per_vcpu, name
        assert spec.vcpu > 0 and spec.memory_gib >= 0, name


def test_a_processor_ccf_does_not_rate_gets_ccf_average(factors: Factors) -> None:
    spec = factors.instance("m6i.xlarge").value
    assert spec.processors == ("Unknown",)
    assert (spec.min_watts_per_vcpu, spec.max_watts_per_vcpu) == (0.74, 3.5)
    assert not spec.rated and factors.instance("m5.large").value.rated
    with pytest.raises(FactorNotFound):  # but not one that CCF does not know at all
        factors.processor_watts(["Pentium"])


@pytest.mark.parametrize(
    "name",
    ["db.r6g.large", "cache.r6g.large", "ml.r6g.large", "r6g.large.search", "kafka.r6g.large"],
)
def test_a_managed_service_node_is_its_ec2_type(factors: Factors, name: str) -> None:
    node, ec2 = factors.instance(name).value, factors.instance("r6g.large").value
    assert node.instance_type == name
    assert (node.vcpu, node.memory_gib, node.processors) == (2, 16, ec2.processors)


@pytest.mark.parametrize("name", ["db.r5", "db.cache.r5.large", "x.r5.large", "r5.large.db", ""])
def test_a_name_in_no_known_form_is_not_found(factors: Factors, name: str) -> None:
    assert not factors.has_instance(name)
    with pytest.raises(FactorNotFound):
        factors.instance(name)


@pytest.mark.parametrize("name", ["inf2.xlarge", "ml.trn1.2xlarge", "f1.2xlarge", "g6f.large"])
def test_an_accelerator_without_figures_is_refused_with_the_reason(
    factors: Factors, name: str
) -> None:
    """Its CPU alone would look like the whole machine."""
    assert not factors.has_instance(name)
    with pytest.raises(FactorNotFound, match="its accelerator has no power figure"):
        factors.instance(name)


@pytest.mark.parametrize(
    ("name", "why"),
    [("db.x2g.large", "no EC2 type x2g.large in CCF"), ("mac2.metal", "are a whole machine's")],
)
def test_what_is_left_out_says_why(factors: Factors, name: str, why: str) -> None:
    with pytest.raises(FactorNotFound, match=why):
        factors.instance(name)


def test_arm_types(factors: Factors) -> None:
    arm = ("a1.large", "t4g.micro", "g5g.xlarge", "t4g.large")
    assert {factors.instance(t).value.arch for t in arm} == {"arm64"}
    assert factors.instance("mac1.metal").value.arch == "x86_64"


@pytest.mark.parametrize(
    ("name", "load"),
    [("m5.large", 0.5), ("t3.micro", 0.1), ("db.t3.medium", 0.2), ("t2.xlarge", 0.225)],
)
def test_the_assumed_load_of_a_burstable_type_is_its_baseline(
    factors: Factors, name: str, load: float
) -> None:
    assert factors.assumed_cpu(name).value == pytest.approx(load)


def test_every_region_with_a_factor_has_a_time_zone_and_a_statement_on_the_second_source() -> None:
    known = Factors.load()
    regions = set(json.loads(SHIPPED.read_text(encoding="utf-8"))["regions"]) - {"unknown"}
    assert regions == set(REGION_TIME_ZONES)
    for region in regions:
        ZoneInfo(REGION_TIME_ZONES[region])
        other = known.other_g_per_kwh(region)  # None is a statement: the file says why
        assert other is None or other.value > 0
    with pytest.raises(FactorNotFound):
        known.other_g_per_kwh("mars-north-1")
