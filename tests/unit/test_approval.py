"""core.approval: rules per environment and path, and who may accept (ADR-0047, ADR-0048)."""

from __future__ import annotations

import pytest

from emissiongate.contracts import Projection
from emissiongate.core import approval
from emissiongate.core.approval import BreakGlass, Claim, exceeded, let_through, needs, problems

PROD = {"name": "production", "environments": ["prod"], "approval": {"separation_of_duties": True}}


def _p(delta: float, env: str | None = "dev", project: str = "", quantified: bool = True):
    """`env` None: the plan does not say."""
    return Projection(
        address=f"aws_instance.x{delta}{env}{project}",
        project=project,
        basis="observed",
        kg_co2e_yr_before=max(-delta, 0.0),
        kg_co2e_yr_after=max(delta, 0.0),
        kwh_yr_delta=0.0,
        usd_yr_delta=None,
        provenance=[],
        quantified=quantified,
        environments=[env] if env else [],
        environments_known=env is not None,
    )


def _gate(*rules: dict, **over) -> dict:
    return {"rules": list(rules), "approval": {"min_reason_chars": 10}} | over


def _claim(by: str = "alice", reason: str = "needed for the launch", **over) -> Claim:
    return Claim(**({"by": by, "reason": reason, "author": "bob", "teams": frozenset()} | over))


# ---- thresholds of a rule ------------------------------------------------------------------------


def test_a_rule_has_its_own_threshold_for_what_it_covers() -> None:
    gate = _gate(PROD | {"ack_kg_co2e_yr": 50.0})
    # 30 + 25 = 55 in prod; the 40 less in dev does not count
    found = exceeded([_p(30, "prod"), _p(25, "prod"), _p(-40, "dev")], gate, {"": ""})
    assert [(x.rule, x.net_kg_co2e_yr, x.threshold_kg_co2e_yr) for x in found] == [
        ("production", pytest.approx(55.0), 50.0)
    ]
    assert exceeded([_p(30, "prod"), _p(19.9, "prod")], gate, {"": ""}) == []
    assert exceeded([_p(500, "dev")], gate, {"": ""}) == []


def test_the_threshold_is_inclusive_and_the_name_has_no_case() -> None:
    gate = _gate(PROD | {"ack_kg_co2e_yr": 50.0})
    assert exceeded([_p(50, "PROD")], gate, {"": ""})


def test_a_threshold_of_zero_is_any_increase() -> None:
    gate = _gate(PROD | {"ack_kg_co2e_yr": 0.0})
    assert exceeded([_p(0.1, "prod")], gate, {"": ""})
    assert not exceeded([_p(500, "dev"), _p(0, "prod")], gate, {"": ""})


def test_an_environment_nobody_can_read_counts_everywhere_but_never_offsets() -> None:
    gate = _gate(PROD | {"ack_kg_co2e_yr": 50.0})
    assert exceeded([_p(60, None)], gate, {"": ""})
    assert exceeded([_p(60, "prod"), _p(-60, None)], gate, {"": ""})  # it may not be prod's


def test_what_is_not_quantified_adds_nothing() -> None:
    gate = _gate(PROD | {"ack_kg_co2e_yr": 1.0})
    assert exceeded([_p(500, "prod", quantified=False)], gate, {"": ""}) == []


def test_a_rule_can_be_for_a_path() -> None:
    gate = _gate({"name": "network", "paths": ["envs/net"], "ack_kg_co2e_yr": 10.0})
    dirs = {"a": "envs/net", "b": "envs/net/vpn", "c": "envs/network", "d": None}
    for project, hit in (("a", True), ("b", True), ("c", False), ("d", True)):
        assert bool(exceeded([_p(20, project=project)], gate, dirs)) is hit, project
    # a project the evaluation does not place counts, like one without a known directory
    assert exceeded([_p(20, project="?")], gate, dirs)
    everywhere = _gate({"name": "all", "paths": ["."], "ack_kg_co2e_yr": 10.0})
    assert exceeded([_p(20, project="c")], everywhere, dirs)


def test_a_rule_for_both_needs_both() -> None:
    gate = _gate({"name": "x", "environments": ["prod"], "paths": ["app"], "ack_kg_co2e_yr": 1.0})
    dirs = {"a": "app", "b": "other"}
    assert exceeded([_p(5, "prod", "a")], gate, dirs)
    assert not exceeded([_p(5, "dev", "a")], gate, dirs)
    assert not exceeded([_p(5, "prod", "b")], gate, dirs)


def test_a_warning_threshold_of_a_rule() -> None:
    gate = _gate({"name": "x", "environments": ["prod"], "warn_kg_co2e_yr": 5.0})
    assert exceeded([_p(6, "prod")], gate, {"": ""}, "warn_kg_co2e_yr")
    assert not exceeded([_p(6, "prod")], gate, {"": ""})


# ---- who may accept ------------------------------------------------------------------------------


def test_only_the_rules_of_what_grows_apply() -> None:
    gate = _gate(PROD)
    assert needs([_p(200, "prod")], gate, {"": ""}).separation_of_duties
    assert needs([_p(200, None)], gate, {"": ""}).separation_of_duties  # fail closed
    assert not needs([_p(200, "dev")], gate, {"": ""}).separation_of_duties
    assert not needs([_p(200, "dev"), _p(-5, "prod")], gate, {"": ""}).separation_of_duties


def test_rules_only_add_up() -> None:
    gate = _gate(
        PROD,
        {
            "name": "b",
            "paths": ["."],
            "approval": {"approvers": {"users": ["carol"]}, "min_reason_chars": 40},
        },
        approval={
            "min_reason_chars": 10,
            "ticket": "OPS-#",
            "approvers": {"teams": ["leads"]},
        },
    )
    got = needs([_p(1, "prod")], gate, {"": ""})
    assert (got.separation_of_duties, got.min_reason_chars, got.tickets) == (True, 40, ("OPS-#",))
    assert [(g.users, g.teams) for g in got.approvers] == [((), ("leads",)), (("carol",), ())]
    assert got.teams == ("leads",)


def test_the_author_may_not_accept_where_two_people_are_needed() -> None:
    need = needs([_p(200, "prod")], _gate(PROD), {"": ""})
    assert problems(need, _claim("alice")) == []
    assert problems(need, _claim("Bob")) == ["someone other than the author must accept it"]
    assert problems(need, _claim("alice", author="")) == ["the author is not known"]


def test_a_named_group_of_people() -> None:
    gate = _gate(approval={"approvers": {"users": ["carol"], "teams": ["leads"]}})
    need = needs([_p(200)], gate, {"": ""})
    assert problems(need, _claim("CAROL")) == []
    assert problems(need, _claim("alice", teams=frozenset({"leads"}))) == []
    assert problems(need, _claim("alice")) == [
        "only the user `carol` or the team `leads` can accept it"
    ]


@pytest.mark.parametrize(
    ("reason", "ok"),
    [
        ("see OPS-12", True),
        ("OPS-12", True),
        ("see OPS-", False),
        ("see DEVOPS-12", False),
        ("see OPS-12a", False),
        ("ops-12", False),
    ],
)
def test_a_ticket(reason: str, ok: bool) -> None:
    need = needs([_p(200)], _gate(approval={"min_reason_chars": 1, "ticket": "OPS-#"}), {"": ""})
    assert (problems(need, _claim(reason=reason)) == []) is ok


def test_a_reason_has_a_length() -> None:
    need = needs([_p(200)], _gate(), {"": ""})
    assert problems(need, _claim(reason="ok")) == ["the reason must have at least 10 characters"]
    assert problems(need, _claim(reason="ok        \n        ")) != []


def test_a_policy_without_these_keys_asks_for_a_reason_only() -> None:
    need = needs([_p(200, "prod")], {}, {"": ""})
    assert problems(need, _claim("bob", "x")) == []


# ---- break-glass -------------------------------------------------------------------------------


def test_break_glass_is_off_until_people_are_named() -> None:
    assert not BreakGlass.of({}).on
    assert not BreakGlass.of({"break_glass": {"label": "eg/break-glass"}}).on
    assert not let_through(BreakGlass.of({}), _claim(), 1)


def test_break_glass_is_for_the_people_it_names() -> None:
    bg = BreakGlass.of({"break_glass": {"label": "eg/break-glass", "teams": ["oncall"]}})
    assert bg.on and bg.teams == ("oncall",)
    assert not let_through(bg, _claim("bob"), 10)
    # the author too: in an incident there may be nobody else
    assert let_through(bg, _claim("bob", teams=frozenset({"oncall"})), 10)
    assert not let_through(bg, _claim("bob", "x", teams=frozenset({"oncall"})), 10)


def test_what_is_asked_is_said_in_words() -> None:
    gate = _gate(PROD, approval={"min_reason_chars": 10, "ticket": "OPS-#"})
    assert approval.describe(needs([_p(200, "prod")], gate, {"": ""})) == [
        "someone other than the author must accept it",
        "the reason must have at least 10 characters",
        "the reason must name a ticket like `OPS-#`",
    ]


def test_where_nobody_can_be_asked_who_may_push_only_named_people_count() -> None:
    policy = {"approval": {"approvers": {"users": ["Alice"], "teams": ["leads"]}}}
    need = needs([_p(100)], policy, {"": ""}, "azure")
    assert problems(need, _claim("alice")) == []
    assert problems(need, _claim("bob", teams=frozenset({"leads"}))) == [
        "the policy does not name the user `bob` as somebody who may"
    ]
    nobody = needs([_p(100)], {}, {"": ""}, "bitbucket")
    assert (
        problems(nobody, _claim("alice")) and "nobody can accept it" in approval.describe(nobody)[0]
    )
    assert problems(needs([_p(100)], {}, {"": ""}, "gitlab"), _claim("alice")) == []
    assert approval.describe(need) == ["only the user `alice` can accept it"]  # and no team
    assert need.teams == ()  # so nobody is asked about one


def test_somebody_has_to_be_named_in_every_group() -> None:
    rule = {"name": "all", "environments": ["dev"], "approval": {"approvers": {"users": ["bob"]}}}
    policy = {"approval": {"approvers": {"users": ["alice", "bob"]}}, "rules": [rule]}
    assert needs([_p(100)], policy, {"": ""}, "azure").users == ("bob",)
    rule["approval"]["approvers"]["users"] = ["carol"]
    both = needs([_p(100)], policy, {"": ""}, "azure")
    assert "no account is among the `users` of every rule" in approval.describe(both)[0]
    assert "the policy does not name the user" in problems(both, _claim("carol"))[0]


def test_a_team_alone_cannot_use_break_glass_where_teams_do_not_count() -> None:
    glass = approval.BreakGlass("eg/break-glass", (), ("leads",))
    assert glass.usable(named=False) and not glass.usable(named=True)
