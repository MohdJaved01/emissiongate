"""`sync-feedback`: outcomes, suppressions for rejections, and predictions (ADR-0068, GATE §7)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import deliveries as d
import pytest

from emissiongate.contracts import CodeRef
from emissiongate.core import consumer, delivery, feedback
from emissiongate.core.delivery import Marker, Opened
from emissiongate.core.ledger import Ledger
from emissiongate.core.policyfile import Suppression
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.deliver import Deliverer
from emissiongate.orchestrator.feedback import FeedbackRun, run

CONFIG = ".emissiongate/config.yml"
WHEN = d.NOW - timedelta(days=9)


def pull(number: int, rid: str, outcome: str, *labels: str, **changes: object) -> Opened:
    mine = Marker("envs", rid, "rightsize", f"aws_autoscaling_group.{rid}")
    given = {
        "number": number,
        "branch": delivery.branch("envs", rid, "rightsize", f"aws_autoscaling_group.{rid}"),
        "outcome": outcome,
        "created_at": WHEN,
        "labels": labels,
        "body": f"text\n{delivery.write_marker(mine)}\n",
        "url": f"https://x/{number}",
    }
    return Opened(**(given | changes))  # type: ignore[arg-type]


def host(tmp_path: Path, config: str | None = d.ALLOWED, *pulls: Opened) -> d.Host:
    files = {"envs/web.tf": d.OLD} | ({CONFIG: config} if config else {})
    d.commit(tmp_path / "repo", files)
    return d.Host(tmp_path / "repo", pulls=list(pulls))


def sync(tmp_path: Path, h: d.Host, propose: bool = True) -> FeedbackRun:
    return run(
        d.settings(tmp_path),
        d.REPO,
        h,
        90,
        checkout=h.repo if propose else None,
        approve=(lambda entries: "a-person") if propose else None,
        clock=lambda: d.NOW,
    )


def test_proposed_and_merged_are_apart(tmp_path: Path) -> None:
    """The figures are from our own records. A pull request without one is only counted."""
    h = host(tmp_path)
    s = d.settings(tmp_path)
    code = CodeRef(commit=h.head("main") or "", directory="envs")
    d.commit(h.repo, {"envs/api.tf": d.OLD})
    code = CodeRef(commit=h.head("main") or "", directory="envs")
    folder = d.sweep(s, code, [d.draft(), d.draft("api", kg_co2e_saved_yr=10.0)])
    Deliverer(s, folder, d.REPO, h.repo, h, lambda x: "p", clock=lambda: d.NOW).run()
    h.pulls[0] = d.replace(h.pulls[0], outcome="merged")
    h.pulls.append(pull(3, "db", "merged"))
    f = sync(tmp_path, h, propose=False).feedback
    assert [r.outcome for r in f.rows] == ["merged", "open", "merged"]
    assert f.proposed_kg_co2e_yr == pytest.approx(108.2)
    assert (f.merged_kg_co2e_yr, f.without_figure) == (98.2, 1)
    assert f.rows[0].address == "aws_autoscaling_group.web"


def test_made_up_figures_are_not_added_to_a_customers(tmp_path: Path) -> None:
    h, s = host(tmp_path), d.settings(tmp_path)
    d.commit(h.repo, {"envs/api.tf": d.OLD})
    code = CodeRef(commit=h.head("main") or "", directory="envs")
    for n, (rid, origin) in enumerate((("web", "customer"), ("api", "synthetic"))):
        other = d.replace(s, runs_dir=s.runs_dir / str(n))
        folder = d.sweep(other, code, [d.draft(rid)], origin=origin)
        Deliverer(s, folder, d.REPO, h.repo, h, lambda x: "p", clock=lambda: d.NOW).run()
    f = sync(tmp_path, h, propose=False).feedback
    assert (f.data_origin, f.proposed_kg_co2e_yr, f.without_figure) == ("customer", 98.2, 1)
    assert [r.data_origin for r in f.rows] == ["customer", None]
    assert f.rows[0].sweep_run_id and f.rows[0].ledger_event_id == 1
    assert any("synthetic" in n for n in f.notes)


def test_a_rejection_becomes_a_suppression_that_people_merge(tmp_path: Path) -> None:
    pulls = (
        pull(1, "web", "closed", "eg/needs-context"),
        pull(2, "db", "closed"),  # nobody said why
        pull(3, "api", "merged", "eg/needs-context"),
        pull(4, "job", "closed", "eg/wrong-fix", "eg/false-positive"),  # two reasons are none
        pull(5, "old", "closed", "eg/wrong-fix", body="somebody changed it"),
    )
    h = host(tmp_path, d.ALLOWED, *pulls)
    done = sync(tmp_path, h)
    assert done.exit_code == 0 and done.feedback.suppressions_pr == "https://x/6"
    assert any("#5" in n for n in done.feedback.notes)
    (branch,) = h.branches
    found = consumer.parse(h.branches[branch][CONFIG])
    (entry,) = found.suppressions
    assert (entry.resource_id, entry.intervention) == ("aws_autoscaling_group.web", "rightsize")
    assert (entry.owner, entry.label) == ("a-reviewer", "eg/needs-context")
    assert entry.until == d.NOW.date() + timedelta(days=180)
    assert found.sweep.pull_requests  # the rest is as it was
    assert not evidence.check(done.run_dir).problems
    events = Ledger(done.run_dir / "ledger.sqlite", "read", lambda: d.NOW).events()
    wrote = [e.tool for e in events if e.tool and e.tool.startswith("github.")]
    assert wrote[-4:-1] == [  # and then how often it was asked
        "github.create_branch",
        "github.commit",
        "github.open",
    ]
    h.calls = []
    again = sync(tmp_path, h)
    assert "still open" in again.feedback.notes[-1] and h.calls == []


def test_what_is_there_already_is_not_proposed_again(tmp_path: Path) -> None:
    entry = (
        "suppressions:\n  - {resource_id: x, intervention: '*', owner: o, reason: r, "
        "until: 2020-01-01, source_pr: https://x/1}\n"
    )
    h = host(tmp_path / "a", d.ALLOWED + entry, pull(1, "web", "closed", "eg/wrong-fix"))
    done = sync(tmp_path / "a", h)
    assert "no rejection" in done.feedback.notes[-1] and h.calls == []
    refused = pull(2, "x", "closed", branch=feedback.branch([1]), body="")
    h = host(tmp_path / "b", d.ALLOWED, pull(1, "web", "closed", "eg/wrong-fix"), refused)
    done = sync(tmp_path / "b", h)
    assert "#2" in done.feedback.notes[-1] and h.calls == []


@pytest.mark.parametrize("config", [None, "version: 1\n"])
def test_a_repository_that_did_not_allow_it_gets_no_proposal(
    tmp_path: Path, config: str | None
) -> None:
    h = host(tmp_path, config, pull(1, "web", "closed", "eg/wrong-fix"))
    done = sync(tmp_path, h)
    assert done.exit_code == 0 and h.calls == []
    assert done.feedback.rows[0].label == "eg/wrong-fix"  # it still says what happened


ENTRY = Suppression.model_validate_json(
    '{"resource_id": "aws_db_instance.db", "intervention": "rightsize", "owner": "o",'
    ' "reason": "a: \\"b\\" # c", "until": "2027-04-04", "source_pr": "https://x/1"}'
)
OLDER = "{resource_id: a, intervention: '*', owner: o, reason: r, until: 2027-01-01}"


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\n",
        "version: 1",
        "# why\nversion: 1  # always\n\ngate:\n  ack_kg_co2e_yr: 100 # ours\n",
        f"version: 1\nsuppressions:\n  - {OLDER}\n",
        f"version: 1\nsuppressions:\n- {OLDER} # keep\n\n# next\nsweep:\n  max_open: 1\n",
        f"version: 1\nsuppressions:\n  - {OLDER}\n  # the last one\n  - {OLDER}",
        "version: 1\nsuppressions: []\n",
        "version: 1\nsuppressions: [] # none\nsweep: {max_open: 1}\n",
        "version: 1\r\nsweep:\r\n  max_open: 1\r\n",
    ],
)
def test_a_file_keeps_everything_that_somebody_wrote(text: str) -> None:
    new = feedback.add(text.encode(), [ENTRY, ENTRY])
    assert new is not None
    was, now = consumer.parse(text.encode()), consumer.parse(new)
    assert now.suppressions == [*was.suppressions, ENTRY, ENTRY]
    kept = [line.strip() for line in text.replace("suppressions: []", "suppressions:").split("\n")]
    assert all(line in new.decode() for line in kept)
    assert ("\r\n" in text) == ("\r\n" in new.decode())


def test_a_file_that_is_not_there_is_made() -> None:
    new = feedback.add(None, [ENTRY])
    assert new and consumer.parse(new).suppressions == [ENTRY]


@pytest.mark.parametrize(
    "text",
    [
        f"version: 1\nsuppressions: [{OLDER}]\n",
        "{version: 1}\n",
        "version: 1\nunknown: 1\n",
        "- 1\n",
        "",
        "version: 1\n...\n",
    ],
)
def test_a_file_that_is_not_certain_is_left_to_a_person(text: str) -> None:
    assert feedback.add(text.encode(), [ENTRY]) is None
