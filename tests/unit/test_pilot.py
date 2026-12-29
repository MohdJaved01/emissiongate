"""`emissiongate evidence summary` (core/pilot.py), with numbers that can be added up by hand."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.contracts import GateResult, GateSuggestion, Projection, Provenance
from emissiongate.core.pilot import PilotError, Run, percentile, summarise
from emissiongate.report.render import render_pilot

OLD_RUN = Path(__file__).resolve().parents[1] / "compat" / "0.7" / "run"
START = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
A, B, C = "a" * 40, "b" * 40, "c" * 40


def row(address: str, before: float, after: float, quantified: bool = True) -> Projection:
    tier = Provenance(source="ccf", version="1", tier="annual")
    return Projection(
        address=address,
        basis="observed",
        kg_co2e_yr_before=before,
        kg_co2e_yr_after=after,
        kwh_yr_delta=0,
        usd_yr_delta=None,
        provenance=[tier] if quantified else [],
        quantified=quantified,
    )


def idea(address: str, delta: float, template: str = "schedule") -> GateSuggestion:
    return GateSuggestion(
        address=address,
        template=template,  # type: ignore[arg-type]
        params={},
        kg_co2e_yr_delta_vs_head=delta,
        plan_ok=True,
        diff="",
    )


def result(head: str, status: str, rows: list[Projection], ideas=(), **more) -> GateResult:
    net = sum(r.kg_co2e_yr_after - r.kg_co2e_yr_before for r in rows if r.quantified)
    said = {"net_kg_co2e_yr_low": net, "net_kg_co2e_yr_high": net, "data_origin": "synthetic"}
    return GateResult(
        pr_number=1,
        base_sha="0" * 40,
        head_sha=head,
        status=status,  # type: ignore[arg-type]
        net_kg_co2e_yr=net,
        changes=[],
        projections=rows,
        suggestions=list(ideas),
        ledger_run_id="r",
        methodology_version="1.2",
        **(said | more),
    )


def run(n: int, pr: int, found: GateResult | None, code: str | None = None, **more) -> Run:
    said = {"repo": "o/r", "factors": "ccf@1", "seconds": float(n)}
    return Run(
        at=START + timedelta(hours=n),
        pr=pr,
        evidence_sha256=f"{n:064x}",
        result=found,
        code=code,
        **(said | more),
    )


# PR 1: +150, too much; a schedule is suggested (-90) and taken in the next commit: +60.
# PR 2: -20. PR 3: +200, accepted. PR 4: no result at all. PR 5: not evaluated.
RUNS = [
    run(
        1, 1, result(A, "ack_required", [row("g.x", 0, 150)], [idea("g.x", -90), idea("g.x", -40)])
    ),
    run(2, 1, result(B, "pass_with_warning", [row("g.x", 0, 60)])),
    run(3, 2, result(A, "pass", [row("g.y", 50, 30), row("g.z", 0, 0, quantified=False)])),
    run(4, 3, result(C, "ack_required", [row("g.w", 0, 200)], [idea("g.w", -70)])),
    run(5, 3, result(C, "accepted", [row("g.w", 0, 200)], [idea("g.w", -70)])),
    run(6, 4, None, "workflow_untrusted"),
    run(7, 5, result(A, "not_evaluated", []), "plan_failed"),
]


def test_a_period_adds_up() -> None:
    s = summarise(RUNS)
    assert (s.runs, s.pull_requests, s.repositories) == (7, 5, 1)
    assert s.last_status == {
        "accepted": 1,
        "no_result": 1,
        "not_evaluated": 1,
        "pass": 1,
        "pass_with_warning": 1,
    }
    assert s.reasons == {"plan_failed": 1, "workflow_untrusted": 1}
    assert (s.needed_acknowledgement, s.accepted, s.break_glass) == (2, 1, 0)
    assert (s.resources_quantified, s.resources_measurable) == (3, 4)
    assert (s.proposed_increases.count, s.proposed_increases.kg_co2e_yr) == (2, 260)  # 60 + 200
    assert (s.proposed_decreases.count, s.proposed_decreases.kg_co2e_yr) == (1, -20)
    # The best one for each resource: -90 and -70, never the -40 as well.
    assert (s.suggestions_offered.count, s.suggestions_offered.kg_co2e_yr) == (2, -160)
    assert (s.suggestions_taken.count, s.suggestions_taken.kg_co2e_yr) == (1, -90)
    assert (s.with_suggestions, s.with_suggestions_taken) == (2, 1)
    assert (s.seconds_p50, s.seconds_p95) == (4, 7)
    assert (s.methodology_versions, s.factors_versions, s.grid_tiers) == (
        ["1.2"],
        ["ccf@1"],
        ["annual"],
    )


def test_nothing_is_merged_unless_somebody_says_so() -> None:
    s = summarise(RUNS)
    assert s.merged is s.merged_increases is s.merged_suggestions is None
    assert "Nothing above is a saving" in render_pilot(s)


def test_merged_is_what_the_merged_commit_had() -> None:
    # 1 with the suggestion, 2 with a commit nobody checked, 3 as accepted; 9 has no run.
    s = summarise(RUNS, {1: B, 2: C, 3: C, 9: A})
    assert (s.merged, s.merged_without_result, s.merged_open) == (3, 1, 0)
    assert (s.merged_increases.count, s.merged_increases.kg_co2e_yr) == (2, 260)
    assert s.merged_decreases.count == 0
    assert (s.merged_suggestions.count, s.merged_suggestions.kg_co2e_yr) == (1, -90)


def test_a_merge_of_an_earlier_commit_has_that_commits_result() -> None:
    s = summarise(RUNS, {1: A, 5: A})
    assert (s.merged, s.merged_open) == (2, 2)  # +150 without an acknowledgement, not evaluated
    assert s.merged_increases.kg_co2e_yr == 150 and s.merged_suggestions.count == 0


def test_a_suggestion_undone_later_was_not_taken() -> None:
    last = run(8, 1, result(C, "ack_required", [row("g.x", 0, 150)]))
    assert summarise([*RUNS, last]).suggestions_taken.count == 0


def test_a_suggestion_counts_only_after_another_commit_and_with_its_figure() -> None:
    first = result(A, "ack_required", [row("g.x", 0, 150)], [idea("g.x", -90)])
    assert summarise([run(1, 1, first), run(2, 1, first)]).suggestions_taken.count == 0
    near = result(B, "pass_with_warning", [row("g.x", 0, 60.001)])
    assert summarise([run(1, 1, first), run(2, 1, near)]).suggestions_taken.count == 0
    gone = result(B, "pass", [row("g.x", 0, 0, quantified=False)])
    assert summarise([run(1, 1, first), run(2, 1, gone)]).suggestions_taken.count == 0


def test_ranges_are_added_as_ranges() -> None:
    wide = result(A, "pass", [row("g.x", 0, 10)], net_kg_co2e_yr_low=4.0, net_kg_co2e_yr_high=16.0)
    s = summarise([run(1, 1, wide), run(2, 2, result(A, "pass", [row("g.x", 0, 5)]))])
    t = s.proposed_increases
    assert (t.kg_co2e_yr, t.kg_co2e_yr_low, t.kg_co2e_yr_high) == (15, 9, 21)
    assert "+15.0 (+9.0 to +21.0)" in render_pilot(s)


def test_the_range_of_a_suggestion_is_sorted_before_it_is_added() -> None:
    """At a high load a saving is larger: -145 there and -35 at a low one. Another suggestion can
    go the other way. Unsorted, the ends would be -35 - 20 and -145 - 10."""
    first = idea("a", -90).model_copy(
        update={"kg_co2e_yr_delta_low": -35.0, "kg_co2e_yr_delta_high": -145.0}
    )
    other = idea("b", -15).model_copy(
        update={"kg_co2e_yr_delta_low": -20.0, "kg_co2e_yr_delta_high": -10.0}
    )
    rows = [row("a", 0, 200), row("b", 0, 50)]
    made = summarise([run(1, A, result(A, "ack_required", rows, [first, other]))])
    offered = made.suggestions_offered
    assert offered.kg_co2e_yr == -105
    assert (offered.kg_co2e_yr_low, offered.kg_co2e_yr_high) == (-165, -45)


def test_the_same_run_given_twice_counts_once() -> None:
    assert summarise([*RUNS, *RUNS]) == summarise(RUNS)


def test_runs_that_do_not_belong_together_are_refused() -> None:
    real = run(9, 9, result(A, "pass", [], data_origin="customer"))
    with pytest.raises(PilotError, match="different data origins"):
        summarise([*RUNS, real])
    with pytest.raises(PilotError, match="one repository"):
        summarise([*RUNS, run(9, 9, None, repo="o/other")], {1: A})
    with pytest.raises(PilotError, match="no publish run"):
        summarise([])


def test_sums_over_two_versions_say_so() -> None:
    other = run(9, 9, result(A, "pass", []), factors="ccf@2")
    text = render_pilot(summarise([*RUNS, other]))
    assert "mix results of different versions" in text
    assert "mix results" not in render_pilot(summarise(RUNS))


@pytest.mark.parametrize(
    ("values", "share", "found"),
    [([], 0.5, None), ([3], 0.95, 3), ([4, 1, 3, 2], 0.5, 2), (range(1, 101), 0.95, 95)],
)
def test_percentiles_are_values_that_were_there(values, share, found) -> None:
    assert percentile(values, share) == found


# ---- the command -------------------------------------------------------------------------------


def _cli(*args: object) -> tuple[int, str]:
    done = CliRunner().invoke(app, ["evidence", "summary", *map(str, args)])
    return done.exit_code, done.output


@pytest.fixture
def artefacts(tmp_path: Path) -> Path:
    """As `gh run download` leaves them: a directory for each artefact, with one for its run."""
    shutil.copytree(OLD_RUN, tmp_path / "runs" / "emissiongate-publish-1" / "the-run")
    return tmp_path / "runs"


def test_real_runs_are_found_and_added(artefacts: Path, tmp_path: Path) -> None:
    code, out = _cli(artefacts, "--json")
    said = json.loads(out)
    assert code == 0 and (said["runs"], said["accepted"]) == (1, 1)
    assert said["proposed_increases"]["kg_co2e_yr"] == 3313.66575096
    merges = tmp_path / "merged.json"
    merges.write_text(json.dumps([{"number": 7, "headRefOid": "a" * 40, "title": "x"}]))
    code, out = _cli(artefacts, "--merged", merges)
    assert code == 0 and "+3,313.7 (+1,349.4 to +5,277.9)" in out
    assert "Of 1 merged pull request with a run, 0 had no result" in out


def test_the_summary_has_no_names(artefacts: Path) -> None:
    for form in ([], ["--json"]):
        out = _cli(artefacts, *form)[1]
        for name in ("alice", "bob", "example/estate", "aws_", "launch in May", "the-run"):
            assert name not in out


def test_a_changed_run_is_refused(artefacts: Path) -> None:
    file = next(artefacts.rglob("the-run/gate_result.json"))
    file.write_text(file.read_text().replace("3313.6", "13.6"))
    code, out = _cli(artefacts)
    assert code == 2 and "not as it was written" in " ".join(out.split())


@pytest.mark.parametrize(
    "text", ["", "{}", "[1]", '[{"number": 7}]', '[{"number": 0, "headRefOid": "x"}]', "[" * 9999]
)
def test_a_list_of_merges_that_is_none(artefacts: Path, tmp_path: Path, text: str) -> None:
    merges = tmp_path / "merged.json"
    merges.write_text(text)
    code, out = _cli(artefacts, "--merged", merges)
    assert code == 2 and "headRefOid" in out


@pytest.mark.parametrize("how", ["no evidence", "empty artefact"])
def test_a_run_that_is_not_complete_is_not_left_out_in_silence(artefacts: Path, how: str) -> None:
    """Without this, deleting one file makes a pilot look better than it was."""
    if how == "no evidence":
        shutil.copytree(artefacts / "emissiongate-publish-1", artefacts / "emissiongate-publish-2")
        next((artefacts / "emissiongate-publish-2").glob("*/evidence.json")).unlink()
    else:
        (artefacts / "emissiongate-publish-2").mkdir()
    code, out = _cli(artefacts)
    assert code == 2 and "has no evidence.json" in " ".join(out.split())


def test_no_run_is_an_error_and_not_an_empty_summary(tmp_path: Path) -> None:
    assert _cli(tmp_path)[0] == 2
    assert _cli(tmp_path / "none")[0] == 2
    assert _cli(OLD_RUN / "evaluation")[0] == 2  # an evaluate run is not what was published
