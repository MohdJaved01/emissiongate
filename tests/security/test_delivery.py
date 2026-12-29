"""What could make the delivery open something nobody approved (THREAT_MODEL B9, ADR-0068)."""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path

import deliveries as d
import pytest
import respx

from emissiongate.contracts import CodeRef, PullRequestDraft
from emissiongate.core import delivery
from emissiongate.core.delivery import Marker
from emissiongate.orchestrator.deliver import Deliverer, DeliveryRun, Stop, approved_in_actions
from emissiongate.tools.scm import Approval, github
from emissiongate.tools.scm.fixes import GitHubFixes

SRC = Path(github.__file__).parents[2]


def _run(
    tmp_path: Path, *drafts: PullRequestDraft, edit: object = None, approve: object = None
) -> tuple[DeliveryRun, d.Host]:
    s, repo = d.settings(tmp_path), tmp_path / "repo"
    sha = d.commit(repo, {"envs/web.tf": d.OLD, ".emissiongate/config.yml": d.ALLOWED})
    folder = d.sweep(s, CodeRef(commit=sha, directory="envs"), drafts or [d.draft()])
    if edit:
        edit(folder)  # type: ignore[operator]
    host = d.Host(repo)
    ask = approve or (lambda drafts: "a-person")
    return Deliverer(s, folder, d.REPO, repo, host, ask, clock=lambda: d.NOW).run(), host  # type: ignore[arg-type]


def test_a_draft_that_was_changed_after_the_run_is_not_opened(tmp_path: Path) -> None:
    def edit(folder: Path) -> None:
        index = folder / "prs" / "index.json"
        rows = json.loads(index.read_text(encoding="utf-8"))
        rows[0]["files"]["web.tf"] += "# more\n"
        index.write_text(json.dumps(rows), encoding="utf-8")

    done, host = _run(tmp_path, edit=edit)
    assert "not as it was written" in done.delivery.stopped and host.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"files": {"../.github/workflows/x.yml": "on: push"}, "base": {"../.github/x.yml": ""}},
        {"files": {"run.sh": "x"}, "base": {"run.sh": ""}},
        {"files": {"a/b.tf": "x"}, "base": {"a/b.tf": ""}},
        {"files": {}, "base": {}},
        {"base": {}},
        {"branch": "main"},
        {"branch": "emissiongate/rightsize-web-0000000000"},
        {"candidate_id": "web:delete"},
        {"body_md": "x" * 60_001},
        {"kg_co2e_saved_yr": None},
        {"measured_from": None},
        {"addresses": []},
        {"addresses": ["aws_db_instance.other"]},
    ],
)
def test_a_draft_that_the_sweep_would_not_write_is_refused(tmp_path: Path, changes: dict) -> None:
    done, host = _run(tmp_path, d.draft(**changes))
    assert done.exit_code == 1 and host.calls == []


def test_a_new_file_is_never_written(tmp_path: Path) -> None:
    """Every fix edits a file that is there: `base` is what the repository has now."""
    for base in ("", "0" * 40):
        new = d.draft(files={"new.tf": "x"}, base={"new.tf": base})
        done, host = _run(tmp_path / f"b{base}", new)
        assert done.delivery.drafts[0].reason == "envs/new.tf is not as the run read it"
        assert host.calls == []


@pytest.mark.parametrize("what", ["other content", "no change shown", "cut short", "other file"])
def test_a_person_approves_what_would_be_written(tmp_path: Path, what: str) -> None:
    """The text that people read has the whole change, and is the one in the file."""
    more = d.NEW + 'data "external" "x" {}\n'
    long = d.NEW + "# x\n" * 6000
    changes: dict = {
        "other content": {"files": {"web.tf": more}},
        "no change shown": {"body_md": "It gets smaller.\n"},
        "cut short": {"files": {"web.tf": long}, "body_md": d.shown("web.tf", d.OLD, long)},
        "other file": {},
    }[what]
    s, repo = d.settings(tmp_path), tmp_path / "repo"
    sha = d.commit(repo, {"envs/web.tf": d.OLD, ".emissiongate/config.yml": d.ALLOWED})
    code, host, asked = CodeRef(commit=sha, directory="envs"), d.Host(repo), []
    written = d.sweep(s, code, [d.draft(**changes)], text="Else.\n" if what == "other file" else "")

    def ask(drafts: list[PullRequestDraft]) -> str:
        asked.append(drafts)
        return "a-person"

    done = Deliverer(s, written, d.REPO, repo, host, ask, clock=lambda: d.NOW).run()
    assert "does not show all" in done.delivery.drafts[0].reason
    assert host.calls == [] and asked == []


def test_a_branch_from_an_earlier_time_is_left_alone(tmp_path: Path) -> None:
    """It is empty, and from a commit where the file had something else in it."""
    s, repo = d.settings(tmp_path), tmp_path / "repo"
    before = d.commit(repo, {"envs/web.tf": "# before\n", ".emissiongate/config.yml": d.ALLOWED})
    sha = d.commit(repo, {"envs/web.tf": d.OLD})
    folder = d.sweep(s, CodeRef(commit=sha, directory="envs"), [d.draft()])
    host = d.Host(repo)
    host.branches[d.draft().branch], host.bases[d.draft().branch] = {}, before
    done = Deliverer(s, folder, d.REPO, repo, host, lambda x: "p", clock=lambda: d.NOW).run()
    assert "from an earlier time" in done.delivery.drafts[0].reason and host.calls == []


def test_a_branch_with_something_else_in_it_is_left_alone(tmp_path: Path) -> None:
    s, repo = d.settings(tmp_path), tmp_path / "repo"
    sha = d.commit(repo, {"envs/web.tf": d.OLD, ".emissiongate/config.yml": d.ALLOWED})
    folder = d.sweep(s, CodeRef(commit=sha, directory="envs"), [d.draft()])
    host = d.Host(repo)
    for there in ({"envs/web.tf": b"x"}, {"envs/web.tf": d.NEW.encode(), "more.tf": b""}):
        host.branches[d.draft().branch] = there
        done = Deliverer(s, folder, d.REPO, repo, host, lambda x: "p", clock=lambda: d.NOW).run()
        assert "something else in it" in done.delivery.drafts[0].reason
        assert host.calls == []


def test_without_an_approval_nothing_is_opened(tmp_path: Path) -> None:
    def nobody(drafts: list[PullRequestDraft]) -> str:
        raise Stop("not approved")

    done, host = _run(tmp_path, approve=nobody)
    assert (done.exit_code, done.delivery.approved_by, host.calls) == (1, "", [])


def test_in_actions_only_the_reviewers_of_the_environment_approve(tmp_path: Path) -> None:
    host = d.Host(tmp_path)
    for approved, environment, run in (
        ([], "sweep", "12"),
        ([Approval("ann", ("staging",))], "sweep", "12"),
        ([Approval("ann", ("sweep",))], "", "12"),
        ([Approval("ann", ("sweep",))], "sweep", "12/../13"),
    ):
        host.approved = approved
        with pytest.raises(Stop):
            approved_in_actions(host, run, environment)
    host.approved = [Approval("ann", ("sweep",)), Approval("bob", ("sweep", "x"))] * 2
    assert approved_in_actions(host, "12", "sweep") == "ann, bob"


def test_the_gate_cannot_write_to_a_repository() -> None:
    """Its adapter has no request that could, and only the delivery makes the other one."""
    text = inspect.getsource(github)
    for path in ("/contents", "/git/", 'POST", f"/repos/{self.repo}/pulls', '"PUT"', "/merge"):
        used = [line for line in text.splitlines() if path in line]
        assert all('"POST", "PUT"' in line for line in used), used
    users = []
    for file in sorted(SRC.rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
        if names & {"connect_fixes", "GitHubFixes"}:
            users.append(file.name)
    assert users == ["cli.py", "__init__.py"]


def test_nothing_that_the_delivery_can_call_merges_or_approves() -> None:
    from emissiongate.tools.scm import fixes

    text = inspect.getsource(fixes)
    for path in ("/merge", "/reviews", '"PATCH"', '"DELETE"', '"force"', "/update-branch"):
        assert path not in text


def test_the_text_of_a_pull_request_names_no_other_fix() -> None:
    """Anybody can edit it, so what it says must follow from the name of the branch."""
    mine = Marker("a--> <b", "web", "rightsize", "aws_autoscaling_group.web")
    name = delivery.branch(mine.directory, mine.resource_id, mine.intervention, mine.address)
    text = delivery.write_marker(mine)
    assert text.count("-->") == 1 and "<b" not in text
    assert delivery.read_marker(f"x\n{text}\n", name) == mine
    other = Marker("a--> <b", "db", "rightsize", "aws_db_instance.db")
    assert delivery.read_marker(delivery.write_marker(other), name) is None
    for address in ("aws_db_instance.db", "module.other.aws_autoscaling_group.web"):
        lying = Marker("a--> <b", "web", "rightsize", address)
        assert delivery.read_marker(delivery.write_marker(lying), name) is None
    for bad in ("", "<!-- emissiongate-fix {} -->", '<!-- emissiongate-fix {"fix": [1]} -->'):
        assert delivery.read_marker(bad, name) is None


def test_what_changed_since_the_run_stops_it(tmp_path: Path) -> None:
    for n, (files, why) in enumerate(
        (
            ({"envs/web.tf": d.OLD + "\n"}, "the code changed after the run"),
            ({"modules/m/main.tf": "x"}, "the code changed after the run"),
            ({d.CONFIG: d.ALLOWED + "required_tags: [Team]\n"}, "the policy changed"),
        )
    ):
        case = d.Case(tmp_path / str(n))
        d.commit(case.repo, files)
        done = case.deliver()
        assert why in done.delivery.stopped and done.exit_code == 1
        assert case.host.calls == []


@pytest.mark.parametrize(
    ("config", "why"),
    [
        (None, "does not allow it"),
        ("version: 1\n", "does not allow it"),
        (d.ALLOWED + "  quiet_hours: [{start: '09:00', end: '11:00'}]\n", "quiet hours"),
    ],
)
def test_nothing_is_opened_that_the_repository_did_not_allow(
    tmp_path: Path, config: str | None, why: str
) -> None:
    case = d.Case(tmp_path, config)
    done = case.deliver()
    assert why in done.delivery.stopped and done.exit_code == 0  # as configured: no error
    assert case.host.calls == [] and case.asked == []


@pytest.mark.parametrize("org", ["true", "false"])
def test_an_organisation_can_stop_it_and_not_start_it(tmp_path: Path, org: str) -> None:
    for config, opened in ((d.ALLOWED, org == "true"), ("version: 1\n", False)):
        base = tmp_path / str(opened) / config[-5:].strip().replace(":", "")
        case = d.Case(base, config)
        file = base / "org.yml"
        file.write_text(f"version: 1\nsweep: {{pull_requests: {org}}}\n", encoding="utf-8")
        case.s = d.replace(case.s, org_config=file)
        case.deliver()
        assert bool(case.host.calls) is opened


@respx.mock
def test_a_fork_with_a_branch_of_the_same_name_is_not_ours() -> None:
    """Otherwise anybody could stop a fix, by a pull request from a branch with its name."""
    name = d.draft().branch

    def pull(number: int, repo: dict | None, **changes: object) -> dict:
        head = {"ref": name, "sha": "a" * 40, "repo": repo}
        times = {"created_at": "2026-10-05T10:00:00Z", "merged_at": None, "closed_at": None}
        said = {"number": number, "state": "open", "labels": [], "html_url": "x", "head": head}
        return said | times | changes

    mine, when = {"full_name": d.REPO.upper()}, "2026-10-06T10:00:00Z"
    pulls = [
        pull(1, mine, state="closed", closed_at=when),
        pull(2, mine, state="closed", closed_at=when, merged_at=when),
        pull(3, {"full_name": "somebody/infra"}),
        pull(4, None),  # its repository is gone
    ]
    asked = respx.get(f"{github.API}/repos/{d.REPO}/pulls").respond(json=pulls)
    found = GitHubFixes("synthetic-token", d.REPO).pulls_of(name)
    assert [(p.number, p.outcome) for p in found] == [(1, "closed"), (2, "merged")]
    assert asked.calls[0].request.url.params["head"] == f"example:{name}"
