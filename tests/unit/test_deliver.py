"""What `emissiongate deliver` opens, and when it does not (ADR-0068)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import deliveries as d
import pytest

from emissiongate.core import delivery
from emissiongate.core.delivery import Marker, Opened
from emissiongate.orchestrator import evidence
from emissiongate.tools.scm import ScmError


def test_an_approved_draft_becomes_one_pull_request(tmp_path: Path) -> None:
    case = d.Case(tmp_path)
    done = case.deliver()
    assert (done.exit_code, done.delivery.stopped, done.delivery.approved_by) == (0, "", "a-person")
    assert case.host.calls == ["create_branch", "commit", "open", "label"]
    (branch,) = case.host.branches
    assert case.host.branches[branch] == {"envs/web.tf": d.NEW.encode()}
    assert case.host.labels == {1: ["emissiongate", "eg/rightsize"]}
    body = case.host.pulls[0].body
    assert "approved by `a-person`" in body
    marker = delivery.read_marker(body, branch)
    assert marker and marker.address == "aws_autoscaling_group.web"
    (row,) = done.delivery.drafts
    assert (row.outcome, row.number, row.kg_co2e_saved_yr) == ("opened", 1, 98.2)
    checked = evidence.check(done.run_dir)
    assert not checked.problems and checked.evidence.kind == "delivery"


def test_a_change_of_something_else_does_not_matter(tmp_path: Path) -> None:
    case = d.Case(tmp_path)
    head = d.commit(case.repo, {"README.md": "y\n"})
    done = case.deliver()
    assert done.delivery.base_sha == head and case.host.pulls


def test_a_commit_that_is_not_on_the_default_branch_is_refused(tmp_path: Path) -> None:
    case = d.Case(tmp_path)
    d.git(case.repo, "checkout", "-qb", "side")
    case.sha = d.commit(case.repo, {"README.md": "side\n"})
    assert "not on main" in case.deliver().delivery.stopped
    case.sha = "a" * 40
    assert "fetch the default branch" in d.Case.deliver(_moved(case)).delivery.stopped


def _moved(case: d.Case) -> d.Case:
    """The same case, with another directory for its runs."""
    case.s = d.replace(case.s, runs_dir=case.s.runs_dir / "2")
    return case


def test_an_old_run_and_one_of_the_future_are_refused(tmp_path: Path) -> None:
    for n, age in enumerate((timedelta(days=7, minutes=1), timedelta(minutes=-6))):
        done = d.Case(tmp_path / str(n)).deliver(started=d.NOW - age)
        assert "run the sweep again" in done.delivery.stopped and done.exit_code == 1


def test_a_suppression_of_today_holds(tmp_path: Path) -> None:
    """The template that the fix edits can be named, too. One that ended yesterday says nothing."""
    entry = (
        "suppressions:\n  - {{resource_id: aws_launch_template.web, intervention: rightsize, "
        "owner: data, reason: synthetic, until: {}}}\n"
    )
    for until, opened in (("2026-10-06", False), ("2026-10-05", True)):
        case = d.Case(tmp_path / until, d.ALLOWED + entry.format(until))
        done = case.deliver()
        assert bool(case.host.pulls) is opened
        assert opened or "suppressed" in done.delivery.drafts[0].reason


def test_the_same_fix_is_not_opened_twice(tmp_path: Path) -> None:
    name = d.draft().branch
    for outcome, opened in (("open", False), ("closed", False), ("merged", True)):
        case = d.Case(tmp_path / outcome)
        long_ago = d.NOW - timedelta(days=90)
        case.host.pulls = [Opened(7, name, outcome, long_ago)]  # type: ignore[arg-type]
        done = case.deliver()
        assert (len(case.host.pulls) == 2) is opened
        assert opened or "#7" in done.delivery.drafts[0].reason


def test_the_limits_count_what_is_open_and_what_is_new(tmp_path: Path) -> None:
    two = (d.draft(), d.draft("api"))
    case = d.Case(tmp_path / "a", d.ALLOWED + "  max_open: 2\n")
    case.host.pulls = [Opened(1, "emissiongate/other", "open", d.NOW - timedelta(days=90))]
    done = case.deliver(*two)
    assert [x.outcome for x in done.delivery.drafts] == ["skipped", "opened"]
    assert case.asked == [["web:rightsize"]]  # a person is asked only for what will be opened
    assert done.delivery.drafts[0].reason == "sweep.max_open is 2"

    case = d.Case(tmp_path / "b", d.ALLOWED + "  max_per_week: 1\n")
    case.host.pulls = [Opened(1, "emissiongate/other", "merged", d.NOW - timedelta(days=6))]
    done = case.deliver(*two)
    assert "nothing to open" in done.delivery.stopped and done.exit_code == 0
    assert case.host.calls == []


@pytest.mark.parametrize("step", ["create_branch", "commit", "open"])
def test_a_run_that_broke_is_taken_up_again(tmp_path: Path, step: str) -> None:
    case = d.Case(tmp_path)
    case.host.fails = step
    broken = case.deliver()
    assert broken.exit_code == 2 and broken.delivery.drafts[0].outcome == "failed"
    case.host.fails, case.host.calls = "", []
    done = case.again(case.s.runs_dir / broken.delivery.sweep_run_id)
    assert done.exit_code == 0 and len(case.host.pulls) == 1
    assert case.host.calls.count("commit") == (0 if step == "open" else 1)


def test_labels_are_not_worth_an_error(tmp_path: Path) -> None:
    case = d.Case(tmp_path)
    case.host.fails = "label"
    done = case.deliver()
    assert done.exit_code == 0 and done.delivery.drafts[0].outcome == "opened"


def test_a_run_that_did_not_finish_or_is_the_demos_is_refused(tmp_path: Path) -> None:
    done = d.Case(tmp_path / "a").deliver(state="FAILED")
    assert "did not finish" in done.delivery.stopped
    case = d.Case(tmp_path / "b")
    folder = d.sweep(case.s, None, [d.draft()])
    assert "of the demo" in case.again(folder).delivery.stopped
    done = d.Case(tmp_path / "c").deliver(d.draft(status="escalated"))
    assert "no drafts" in done.delivery.stopped and done.exit_code == 0


def test_quiet_hours_over_midnight_belong_to_the_day_they_start_on() -> None:
    from emissiongate.core.policyfile import QuietHours

    rule = QuietHours(time_zone="Europe/Berlin", days=["fri"], start="18:00", end="08:00")
    friday = d.NOW.replace(day=9)
    for hour, day, quiet in ((15, 9, False), (16, 9, True), (5, 10, True), (6, 10, False)):
        assert delivery.quiet([rule], friday.replace(day=day, hour=hour)) is quiet  # CEST: +2
    whole = QuietHours(days=["tue"], start="00:00", end="00:00")
    assert delivery.quiet([whole], d.NOW) and not delivery.quiet([whole], friday)


def test_the_record_can_be_read_as_json(tmp_path: Path) -> None:
    done = d.Case(tmp_path).deliver()
    doc = json.loads((done.run_dir / "delivery.json").read_text(encoding="utf-8"))
    assert doc["drafts"][0]["url"] == "https://x/1" and doc["repo"] == d.REPO


def test_a_fix_waits_until_the_loads_are_of_what_it_is_now(tmp_path: Path) -> None:
    """A type that was made smaller three weeks ago looks idle, by the loads from before. What
    counts is when the loads begin, not how long ago it was."""
    marker = Marker("envs", "web", "graviton", "aws_autoscaling_group.web")
    name = delivery.branch("envs", "web", "graviton", marker.address)
    # The text is not asked: anybody can edit it.
    for days, begins, opened in ((34, 36, False), (37, 36, True), (37, 70, False), (20, 19, True)):
        case = d.Case(tmp_path / f"{days}-{begins}")
        long_ago, closed = d.NOW - timedelta(days=90), d.NOW - timedelta(days=days)
        body = delivery.write_marker(marker)
        case.host.pulls = [Opened(7, name, "merged", long_ago, closed_at=closed, body="")]
        done = case.deliver(d.draft(measured_from=d.NOW - timedelta(days=begins)))
        assert (len(case.host.pulls) == 2) is opened
        assert opened or "#7 changed it" in done.delivery.drafts[0].reason
    other = d.Case(tmp_path / "other")
    other.host.pulls = [Opened(7, name, "merged", long_ago, closed_at=d.NOW, body=body)]
    assert other.deliver(d.draft("api")).delivery.drafts[0].outcome == "opened"


def test_a_branch_that_someone_was_faster_on_does_not_stop_the_others(tmp_path: Path) -> None:
    class Busy(d.Host):
        def commit(self, branch: str, *more: object) -> str:
            if "-web-" in branch:
                raise ScmError("PUT envs/web.tf: HTTP 409", 409)
            return super().commit(branch, *more)  # type: ignore[arg-type]

    case = d.Case(tmp_path)
    case.host = Busy(case.repo)
    done = case.deliver(d.draft(), d.draft("api"))
    outcomes = {x.candidate_id: x.outcome for x in done.delivery.drafts}
    assert outcomes == {"web:rightsize": "skipped", "api:rightsize": "opened"}
    assert done.exit_code == 0
