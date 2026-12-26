from datetime import date

import pytest

from emissiongate.config import load_settings
from emissiongate.contracts import Resource
from emissiongate.core.policy import Policy, PolicyError

SETTINGS = load_settings()
TODAY = date(2026, 10, 5)


def _policy(*suppressed: dict, **over) -> Policy:
    entries = [
        {"owner": "web-team", "reason": "test", "until": "2026-12-01"} | e for e in suppressed
    ]
    return Policy.from_docs(SETTINGS.policy() | over, {"version": 1, "suppressions": entries})


def _res(tags: dict[str, str]) -> Resource:
    return Resource(resource_id="r", kind="ec2_asg", region="eu-west-1", tags=tags)


def test_missing_required_tag_fails_closed() -> None:
    v = _policy().evaluate(_res({"Environment": "dev"}), TODAY)
    assert v.refused and "missing-tag:Owner" in v.blocked_by


def test_protected_tag_refuses() -> None:
    v = _policy().evaluate(_res({"Environment": "prod", "Owner": "x", "Role": "DR"}), TODAY)
    assert v.refused


def test_regulatory_retention_restricts_to_tiering() -> None:
    tags = {"Environment": "prod", "Owner": "x", "Retention": "Regulatory"}
    v = _policy().evaluate(_res(tags), TODAY)
    assert v.allowed == ("storage_tier",)
    assert "expiration" in v.forbid


def test_unknown_policy_state_raises() -> None:
    with pytest.raises(PolicyError):
        Policy.from_docs({"required_tags": []}, {"version": 1, "suppressions": []})
    with pytest.raises(PolicyError):
        Policy.from_docs(SETTINGS.policy(), None)
    with pytest.raises(PolicyError):
        _policy(missing_required_tag="allow")


def test_suppression_removes_intervention_until_expiry() -> None:
    p = _policy({"resource_id": "r", "intervention": "schedule"})
    v = p.evaluate(_res({"Environment": "dev", "Owner": "x"}), TODAY)
    assert "schedule" not in v.allowed
    v_later = p.evaluate(_res({"Environment": "dev", "Owner": "x"}), date(2027, 1, 1))
    assert "schedule" in v_later.allowed


def test_an_expired_suppression_is_listed() -> None:
    p = _policy(
        {"resource_id": "r", "intervention": "schedule", "until": "2026-10-04"},
        {"resource_id": "other", "intervention": "*", "until": "2026-10-04"},
        {"resource_id": "r", "intervention": "graviton", "until": "2026-10-05"},  # its last day
    )
    assert [e.resource_id for e in p.expired(TODAY)] == ["r", "other"]
    assert [e.intervention for e in p.expired(TODAY, _res({}))] == ["schedule"]


@pytest.mark.parametrize("key", ["owner", "reason", "until"])
def test_a_suppression_has_an_owner_a_reason_and_an_end(key: str) -> None:
    entry = {"resource_id": "r", "intervention": "*"} | {
        k: v for k, v in (("owner", "a"), ("reason", "b"), ("until", "2027-01-01")) if k != key
    }
    with pytest.raises(PolicyError, match=f"suppressions.0.{key}: Field required"):
        Policy.from_docs(SETTINGS.policy(), {"version": 1, "suppressions": [entry]})


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"mystery": 1}, "mystery: Extra inputs"),
        ({"version": 2}, "version"),
        ({"required_tags": "Owner"}, "required_tags"),
        ({"advisory_only": ["region_shift"]}, "decommission are always advisory"),
        ({"advisory_only": []}, "decommission are always advisory"),
        ({"ceilings": SETTINGS.policy()["ceilings"] | {"max_repair_attempts": 4}}, "less than"),
        ({"ceilings": SETTINGS.policy()["ceilings"] | {"max_wall_seconds": "1800"}}, "max_wall"),
        ({"thresholds": SETTINGS.policy()["thresholds"] | {"idle": 1}}, "thresholds.idle: Extra"),
        ({"gate": SETTINGS.policy()["gate"] | {"watch": 1}}, "gate.watch: Extra"),
        ({"gate": {"warn_kg_co2e_yr": 1.0}}, "gate: missing ack_kg_co2e_yr, ack_label"),
        ({"llm": {"providers": ["somewhere"]}}, "llm.providers"),
    ],
)
def test_a_policy_file_is_read_strictly(over: dict, why: str) -> None:
    with pytest.raises(PolicyError, match=why):
        _policy(**over)


def test_a_tag_nobody_can_read_yet_refuses() -> None:
    tags = {"Environment": "dev", "Owner": "x"}
    assert not _policy().evaluate(_res(tags), TODAY, {"CostCentre"}).refused  # no rule needs it
    v = _policy().evaluate(_res(tags), TODAY, {"Role"})
    assert v.refused and v.blocked_by == ("unknown-tag:Role",)
    v = _policy().evaluate(_res(tags), TODAY, {"*"})
    assert v.refused and "unknown-tag:Role" in v.blocked_by


def test_a_suppression_may_name_the_address() -> None:
    p = _policy({"resource_id": "aws_instance.web", "intervention": "*"})
    r = _res({"Environment": "dev", "Owner": "x"})
    assert not p.evaluate(r, TODAY).refused
    assert p.evaluate(r.model_copy(update={"tf_address": "aws_instance.web"}), TODAY).refused


@pytest.mark.parametrize(
    "schedule", [["0 8 1 * *", "0 20 1 * *"], ["0 8 * * *"], "daily", None, [1, 2]]
)
def test_an_assumed_schedule_without_known_hours_is_refused(schedule: object) -> None:
    gate = SETTINGS.policy()["gate"] | {"assumed_schedule": schedule}
    with pytest.raises(PolicyError, match="assumed_schedule"):
        _policy(gate=gate)
