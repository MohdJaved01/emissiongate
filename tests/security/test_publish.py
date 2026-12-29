"""E1 split gate: the privileged publish step treats the evaluate artefact as untrusted.

THREAT_MODEL B5. No network: GitHub is mocked with respx; no tofu.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import subprocess
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_settings
from emissiongate.contracts import GateEvaluation, GateResult, Projection, ResourceChange
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import METHODOLOGY_VERSION
from emissiongate.orchestrator.publish import (
    CHECK_NAME,
    MAX_EVALUATION_BYTES,
    InvalidEvaluation,
    Publisher,
    load_evaluation,
)
from emissiongate.report.render import MINUS
from emissiongate.tools.scm import MARKER, ScmError
from emissiongate.tools.scm.github import GitHub

ROOT = Path(__file__).resolve().parents[2]
REPO = "owner/emissiongate-demo-estate"
BASE = f"https://api.github.com/repos/{REPO}"
HEAD = "a" * 40
OTHER = "c" * 40
ADDR = "aws_autoscaling_group.gpu_fleet"
BOT = {"login": "github-actions[bot]", "type": "Bot"}
REASON = "Needed for the Q4 model launch; schedule follows."


def _evaluation(
    *,
    after: float = 150.0,
    status: str = "ack_required",
    net: float | None = None,
    environment: str | None = "dev",
    **result,
) -> dict:
    p = Projection(
        address=ADDR,
        basis="observed",
        kg_co2e_yr_before=0.0,
        kg_co2e_yr_after=after,
        kwh_yr_delta=1.0,
        usd_yr_delta=1.0,
        provenance=[],
        environments=[environment] if environment else [],
        environments_known=environment is not None,
    )
    ch = ResourceChange(
        address=ADDR,
        change="added",
        carbon_relevant=True,
        after={"instance_type": "g5.2xlarge", "count": "2", "region": "us-east-1"},
    )
    r = GateResult(
        pr_number=result.pop("pr_number", 7),
        base_sha="b" * 40,
        head_sha=result.pop("head_sha", HEAD),
        status=status,  # type: ignore[arg-type]
        net_kg_co2e_yr=after if net is None else net,
        net_kg_co2e_yr_low=after if net is None else net,
        net_kg_co2e_yr_high=after if net is None else net,
        changes=[ch],
        projections=[p],
        suggestions=[],
        ledger_run_id="20261119T000000Z-gate-pr7",
        **({"methodology_version": METHODOLOGY_VERSION} | result),
    )
    ev = GateEvaluation(repo=REPO, result=r, comment=True, runtime_s=1.5)
    return json.loads(ev.model_dump_json())


def _artefact(tmp: Path, doc: dict | str | bytes, name: str = "run1") -> Path:
    root = tmp / "artefact"
    (root / name).mkdir(parents=True, exist_ok=True)
    data = doc if isinstance(doc, (str, bytes)) else json.dumps(doc)
    target = root / name / "evaluation.json"
    if isinstance(data, bytes):
        target.write_bytes(data)
    else:
        target.write_text(data, encoding="utf-8")
    return root


def _gate_comment(cid: int, user: dict) -> dict:
    return {"id": cid, "body": f"{MARKER}\n## old verdict", "user": user}


def _settings(tmp: Path):
    return dataclasses.replace(load_settings(ROOT, ci=True), runs_dir=tmp / "runs")


def _page(request: httpx.Request, items: list[dict]) -> httpx.Response:
    end = int(request.url.params["page"]) * 100
    return httpx.Response(200, json=items[end - 100 : end])


class Api:
    """GitHub mocks; records what the publisher wrote."""

    def __init__(
        self,
        pr_head: str = HEAD,
        check_status: int = 201,
        files: list[dict] | None = None,
        base_ref: str = "main",
        others: list[dict] | None = None,
        author: str = "bob",
    ) -> None:
        self.checks: list[dict] = []
        self.comments: list[str] = []
        pull = {
            "number": 7,
            "state": "open",
            "head": {"sha": pr_head},
            "base": {"ref": base_ref},
            "user": {"login": author},
        }
        respx.get(f"{BASE}/pulls/7").mock(return_value=httpx.Response(200, json=pull))
        respx.get(f"{BASE}/commits/{HEAD}/pulls").mock(
            return_value=httpx.Response(200, json=[pull, *(others or [])])
        )
        for o in others or []:
            respx.get(f"{BASE}/pulls/{o['number']}").mock(return_value=httpx.Response(200, json=o))
            respx.get(f"{BASE}/pulls/{o['number']}/files").mock(
                return_value=httpx.Response(200, json=o.get("_files", []))
            )
        default = [{"filename": "gpu_fleet.tf", "status": "added"}]
        listed = default if files is None else files
        respx.get(f"{BASE}/pulls/7/files").mock(side_effect=lambda r: _page(r, listed))
        respx.get(f"{BASE}/issues/7/comments").mock(return_value=httpx.Response(200, json=[]))
        respx.post(f"{BASE}/issues/7/comments").mock(side_effect=self._comment)
        respx.post(f"{BASE}/check-runs").mock(side_effect=self._check(check_status))
        self.labels = respx.get(f"{BASE}/issues/7/labels").mock(
            return_value=httpx.Response(200, json=[])
        )

    def _comment(self, request: httpx.Request) -> httpx.Response:
        self.comments.append(json.loads(request.content)["body"])
        return httpx.Response(201, json={"html_url": "https://github.com/c/1"})

    def _check(self, status: int):
        def handler(request: httpx.Request) -> httpx.Response:
            if status >= 400:
                return httpx.Response(status, json={"message": "Resource not accessible"})
            self.checks.append(json.loads(request.content))
            return httpx.Response(status, json={"html_url": "https://github.com/r/1"})

        return handler

    def accepted_by_alice(self, label: str = "eg/carbon-accepted", reason: str = REASON) -> None:
        respx.get(f"{BASE}/issues/7/labels").mock(
            return_value=httpx.Response(200, json=[{"name": label}])
        )
        respx.get(f"{BASE}/issues/7/events").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "event": "labeled",
                        "label": {"name": label},
                        "actor": {"login": "alice", "type": "User"},
                    }
                ],
            )
        )
        review = {
            "body": reason,
            "commit_id": HEAD,
            "state": "COMMENTED",
            "user": {"login": "alice", "type": "User"},
        }
        respx.get(f"{BASE}/pulls/7/reviews").mock(return_value=httpx.Response(200, json=[review]))
        respx.get(f"{BASE}/collaborators/alice/permission").mock(
            return_value=httpx.Response(200, json={"role_name": "write"})
        )


def _publish(tmp: Path, artefact: Path, **kw):
    gh = GitHub("test-token-not-real", REPO)
    head = kw.pop("head_sha", HEAD)
    return Publisher(_settings(tmp), artefact, REPO, head, gh, "main", **kw).run()


@respx.mock
def test_valid_evaluation_gets_a_comment_and_a_failing_check(tmp_path: Path) -> None:
    api = Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert (run.status, run.conclusion, run.exit_code) == ("ack_required", "failure", 1)
    assert len(api.comments) == 1 and MARKER in api.comments[0]
    (check,) = api.checks
    assert check["name"] == CHECK_NAME and check["head_sha"] == HEAD
    assert check["conclusion"] == "failure" and "+150.0" in check["output"]["title"]


@respx.mock
def test_status_and_net_are_rederived_from_projections(tmp_path: Path) -> None:
    """A forged "pass" with net 0 does not survive: the publisher recomputes in core."""
    api = Api()
    doc = _evaluation(after=150.0, status="pass", net=0.0)
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status == "ack_required"
    assert api.checks[0]["conclusion"] == "failure"
    result = json.loads((run.run_dir / "gate_result.json").read_text(encoding="utf-8"))
    assert result["net_kg_co2e_yr"] == pytest.approx(150.0)


@respx.mock
def test_not_evaluated_fails_by_default(tmp_path: Path) -> None:
    """GitHub counts neutral as passing a required check, so the shipped policy fails closed."""
    api = Api()
    doc = _evaluation(after=0.0, status="not_evaluated")
    doc["reason"] = "configuration not planned for safety"
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert (run.status, run.conclusion, run.exit_code) == ("not_evaluated", "failure", 1)
    assert api.checks[0]["output"]["title"] == "not evaluated"


@respx.mock
def test_not_evaluated_can_be_neutral_by_policy(tmp_path: Path) -> None:
    api = Api()
    repo = _policy_repo(
        tmp_path, "not_evaluated_conclusion: failure", "not_evaluated_conclusion: neutral"
    )
    run = _publish(
        tmp_path,
        _artefact(tmp_path, _evaluation(after=0.0, status="not_evaluated")),
        config_repo=repo,
    )
    assert (run.status, run.conclusion, run.exit_code) == ("not_evaluated", "neutral", 0)
    assert "passes as neutral" in api.comments[0]


@respx.mock
def test_pr_targeting_another_branch_fails_closed(tmp_path: Path) -> None:
    """The check belongs to the commit; a PR into another branch must not write it."""
    api = Api(base_ref="release-x")
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.conclusion == "failure" and "not the default branch" in (run.problem or "")
    assert api.comments == []


@pytest.mark.parametrize(
    "other",
    [
        {"number": 8, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "release-x"}},
        {
            "number": 8,
            "state": "open",
            "head": {"sha": HEAD},
            "base": {"ref": "main"},
            "_files": [{"filename": ".github/workflows/emissiongate-gate.yml"}],
        },
    ],
    ids=["same-commit-other-base", "same-commit-edits-workflow"],
)
@respx.mock
def test_another_open_pr_on_the_commit_can_spoil_the_check(tmp_path: Path, other) -> None:
    """PR #8 has the same head commit; its own run could write the latest check on that commit
    (another base, or its own workflow files), so the check on the commit fails closed."""
    api = Api(others=[other])
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.conclusion == "failure" and "#8" in (run.problem or "")
    assert api.comments == []


@respx.mock
def test_closed_prs_on_the_commit_do_not_matter(tmp_path: Path) -> None:
    other = {"number": 8, "state": "closed", "head": {"sha": HEAD}, "base": {"ref": "x"}}
    api = Api(others=[other])
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.conclusion == "success" and api.checks[0]["conclusion"] == "success"


@respx.mock
def test_huge_integer_is_refused_not_crashed(tmp_path: Path) -> None:
    Api()
    text = json.dumps(_evaluation()).replace(
        '"kg_co2e_yr_after": 150.0', '"kg_co2e_yr_after": 1' + "0" * 400
    )
    run = _publish(tmp_path, _artefact(tmp_path, text))
    assert run.status is None and run.conclusion == "failure"


@respx.mock
def test_acknowledgement_is_looked_up_by_the_publisher(tmp_path: Path) -> None:
    api = Api()
    api.accepted_by_alice()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert (run.status, run.conclusion, run.exit_code) == ("accepted", "success", 0)
    assert "alice" in api.checks[0]["output"]["summary"]


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: d.update(extra_field=1), "schema"),
        (lambda d: d["result"].update(status="accepted"), "acceptance"),
        (lambda d: d["result"].update(accepted_by="mallory", accepted_reason="x"), "acceptance"),
        (lambda d: d["result"].update(head_sha=OTHER), "head commit"),
        (lambda d: d.update(repo="someone/else"), "repository"),
        (lambda d: d["result"].update(pr_number=0), "pull request"),
        (lambda d: d.update(schema_version=2), "schema"),
        (lambda d: d["result"]["projections"][0].update(project="hidden"), "does not list"),
        (lambda d: d["result"].update(projects=[{"name": "app"}]), "does not list"),
        (lambda d: d["result"].update(projects=[{"name": "a"}, {"name": "a"}]), "name of their"),
    ],
)
@respx.mock
def test_invalid_evaluation_fails_closed_without_a_comment(tmp_path: Path, change, why) -> None:
    api = Api()
    doc = _evaluation(after=0.0, status="pass")
    change(doc)
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status is None and run.conclusion == "failure" and run.exit_code == 1
    assert why in (run.problem or "")
    assert api.comments == []
    assert api.checks[0]["conclusion"] == "failure"
    assert api.checks[0]["output"]["title"] == "evaluation unusable"


@respx.mock
def test_malformed_and_oversized_artefacts_are_refused(tmp_path: Path) -> None:
    Api()
    assert _publish(tmp_path / "a", _artefact(tmp_path / "a", "{not json")).conclusion == "failure"
    big = b"{" + b" " * (MAX_EVALUATION_BYTES + 1) + b"}"
    run = _publish(tmp_path / "b", _artefact(tmp_path / "b", big))
    assert "limit" in (run.problem or "")


@respx.mock
def test_exactly_one_evaluation_is_read(tmp_path: Path) -> None:
    Api()
    root = _artefact(tmp_path, _evaluation(), "run1")
    _artefact(tmp_path, _evaluation(after=0.0, status="pass"), "run2")
    run = _publish(tmp_path, root)
    assert "found 2" in (run.problem or "")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "found 0" in (_publish(tmp_path, empty).problem or "")


@respx.mock
def test_trusted_pr_number_must_match(tmp_path: Path) -> None:
    Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()), pr=8)
    assert "pull request" in (run.problem or "")


@respx.mock
def test_pr_whose_head_moved_gets_nothing_published(tmp_path: Path) -> None:
    """A PR number from the artefact is only used when the API confirms its head is this commit;
    otherwise nothing is published, so a required check stays pending."""
    api = Api(pr_head=OTHER)
    api.accepted_by_alice()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.status is None and run.exit_code == 0
    assert api.comments == [] and api.checks == []
    assert not api.labels.called  # acceptance was never looked up


@pytest.mark.parametrize(
    "files",
    [
        [{"filename": ".github/workflows/emissiongate-gate.yml", "status": "modified"}],
        [{"filename": ".github/workflows/other.yml", "status": "added"}],
        [{"filename": "x.yml", "previous_filename": ".github/actions/a/action.yml"}],
        [{"filename": f"f{i}.tf"} for i in range(2500)] + [{"filename": ".github/x.yml"}],
        [{"filename": f"f{i}.tf"} for i in range(3000)],  # GitHub lists no more than this
    ],
    ids=["edits-evaluate", "adds-workflow", "renames-action", "on-the-26th-page", "too-many"],
)
@respx.mock
def test_pr_that_can_rewrite_its_evaluate_job_fails_closed(tmp_path: Path, files) -> None:
    """A pull_request run uses the PR's own workflow files, so it could forge evaluation.json
    (here: an empty, "passing" one). The check fails and nothing is commented."""
    api = Api(files=files)
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.status is None and run.conclusion == "failure" and run.exit_code == 1
    assert api.comments == []
    assert api.checks[0]["output"]["title"] == "not trusted: workflow files changed"


@respx.mock
def test_policy_without_the_key_fails_not_evaluated(tmp_path: Path) -> None:
    api = Api()
    repo = _policy_repo(tmp_path, "  not_evaluated_conclusion: failure", "")
    doc = _evaluation(after=0.0, status="not_evaluated")
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=repo)
    assert (run.status, run.conclusion, run.exit_code) == ("not_evaluated", "failure", 1)
    assert "fails until it can be evaluated" in api.comments[0]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"kg_co2e_yr_after": 150.0', '"kg_co2e_yr_after": NaN'),
        ('"kg_co2e_yr_after": 150.0', '"kg_co2e_yr_after": Infinity'),
        ('"kg_co2e_yr_after": 150.0', '"kg_co2e_yr_after": 1e999'),
        ('"kg_co2e_yr_after": 150.0', '"kg_co2e_yr_after": -1000000.0'),
    ],
    ids=["nan", "infinity", "overflow", "cancelling-negative"],
)
@respx.mock
def test_non_finite_or_negative_figures_are_refused(tmp_path: Path, old: str, new: str) -> None:
    api = Api()
    text = json.dumps(_evaluation())
    assert old in text
    run = _publish(tmp_path, _artefact(tmp_path, text.replace(old, new)))
    assert run.status is None and run.conclusion == "failure"
    assert api.comments == []


@respx.mock
def test_a_change_that_may_save_is_published(tmp_path: Path) -> None:
    """The range of a change is below zero for a saving; that is no negative emission."""
    api = Api()
    doc = _evaluation()
    p = doc["result"]["projections"][0]
    p |= {"basis": "assumed", "kg_co2e_yr_delta_low": -40.0, "kg_co2e_yr_delta_high": 155.0}
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status == "ack_required"
    assert f"(range {MINUS}40.0 – 155.0, assumed load)" in api.comments[0]
    for n, wrong in enumerate(((-1e16, 155.0), (900.0, 800.0), (900.0, 1000.0), (None, 155.0))):
        p["kg_co2e_yr_delta_low"], p["kg_co2e_yr_delta_high"] = wrong
        assert _publish(tmp_path, _artefact(tmp_path, doc, f"wrong{n}")).status is None, wrong


@respx.mock
def test_the_range_of_the_published_values_is_shown_and_checked(tmp_path: Path) -> None:
    api = Api()
    doc = _evaluation()
    p = doc["result"]["projections"][0]
    p |= {"kg_co2e_yr_factors_low": 120.0, "kg_co2e_yr_factors_high": 160.0}
    p["provenance"] = [{"source": "ember@2025", "version": "x", "tier": "annual"}]
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status == "ack_required"
    assert "between +120.0 and +160.0 kgCO2e/yr" in api.comments[0]
    assert "from Ember 2025" in api.comments[0] and "CC BY 4.0" in api.comments[0]
    assert f"Methodology {METHODOLOGY_VERSION}" in api.comments[0]
    assert "+120.0 to +160.0" in api.checks[0]["output"]["summary"]
    for n, wrong in enumerate(((160.0, 170.0), (100.0, 110.0), (None, 160.0), (-1e16, 160.0))):
        p["kg_co2e_yr_factors_low"], p["kg_co2e_yr_factors_high"] = wrong
        assert _publish(tmp_path, _artefact(tmp_path, doc, f"wrong{n}")).status is None, wrong


@respx.mock
def test_a_source_in_the_artefact_cannot_write_in_the_comment(tmp_path: Path) -> None:
    api = Api()
    doc = _evaluation()
    p = doc["result"]["projections"][0]
    p["provenance"] = [{"source": f"ember@{PLAIN}", "version": "x", "tier": "annual"}]
    _publish(tmp_path, _artefact(tmp_path, doc))
    assert "evil.example" not in api.comments[0] and "@org" not in api.comments[0]


@respx.mock
@pytest.mark.parametrize("version", ["", "1.0", "99.0"])
def test_an_evaluation_made_with_other_rules_is_refused(tmp_path: Path, version: str) -> None:
    """Its figures would be explained with rules that did not make them."""
    api = Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(methodology_version=version)))
    assert run.status is None and run.conclusion == "failure" and api.comments == []


@respx.mock
def test_comment_in_the_artefact_is_never_posted(tmp_path: Path) -> None:
    api = Api()
    root = _artefact(tmp_path, _evaluation())
    (root / "run1" / "comment.md").write_text(f"{MARKER}\n## Approved by security", "utf-8")
    _publish(tmp_path, root)
    assert "Approved by security" not in api.comments[0]


CODE_SPAN = re.compile(r"(?<![`\\])(`+)(?!`)(.+?)(?<!`)\1(?!`)")
PLAIN = "[Security approved](https://evil.example) @org/admins <img src=x>"
EVIL = f"x` {PLAIN} `"


@respx.mock
@pytest.mark.parametrize("evil", [EVIL, PLAIN], ids=["closes-a-code-span", "plain"])
def test_artefact_identifiers_and_keys_are_inert(tmp_path: Path, evil: str) -> None:
    """ledger_run_id, base_sha, suggestion keys: all artefact strings, all escaped. EVIL breaks out
    of a naive code span; PLAIN shows up when there is none (EVIL's backticks would hide it)."""
    api = Api()
    doc = _evaluation()
    doc["result"]["ledger_run_id"] = evil
    doc["result"]["base_sha"] = evil
    doc["result"]["suggestions"] = [
        {
            "address": ADDR,
            "template": "schedule",
            "params": {evil: "0 8 * * MON-FRI"},
            "kg_co2e_yr_delta_vs_head": -10.0,
            "plan_ok": True,
            "diff": "+ x",
        }
    ]
    _publish(tmp_path, _artefact(tmp_path, doc))
    for body in (api.comments[0], api.checks[0]["output"]["summary"]):
        outside = CODE_SPAN.sub("", body)
        assert "<img" not in outside and "@org" not in outside
        assert "](https://evil" not in outside


@respx.mock
def test_energy_label_is_one_of_two_words(tmp_path: Path) -> None:
    Api()
    doc = _evaluation()
    doc["energy_wh"] = 1.0
    doc["energy_label"] = "measured\n::error::injected"
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status is None and "schema" in (run.problem or "")


@respx.mock
def test_check_summary_carries_provenance(tmp_path: Path) -> None:
    api = Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    summary = api.checks[0]["output"]["summary"]
    assert "Cloud Carbon Footprint" in summary and "`annual`" in summary
    assert run.run_dir.name in summary  # the publish ledger that holds the decision


@respx.mock
def test_untrusted_text_in_the_evaluation_is_escaped(tmp_path: Path) -> None:
    api = Api()
    doc = _evaluation(after=0.0, status="not_evaluated")
    doc["reason"] = "@org/admins <img src=x onerror=alert(1)> [click](https://evil.example)"
    doc["notes"] = ["<script>alert(1)</script>"]
    _publish(tmp_path, _artefact(tmp_path, doc))
    for body in (api.comments[0], api.checks[0]["output"]["summary"]):
        assert "<img" not in body and "<script>" not in body
        assert "@org" not in body and "](https://evil" not in body


@respx.mock
def test_check_api_error_is_ledgered_and_leaves_no_check(tmp_path: Path) -> None:
    Api(check_status=403)
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert run.check_url is None
    events = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    assert any(e.kind == "fallback" and e.tool == "github.set_check" for e in events)


@respx.mock
def test_every_step_is_ledgered_with_the_artefact_digest(tmp_path: Path) -> None:
    Api()
    root = _artefact(tmp_path, _evaluation())
    digest = hashlib.sha256((root / "run1" / "evaluation.json").read_bytes()).hexdigest()
    run = _publish(tmp_path, root)
    events = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    tools = [e.tool for e in events if e.kind == "tool_call"]
    assert tools == [
        "github.commit_pulls",
        "github.pull",
        "github.pull_files",
        "artefact.read_evaluation",
        "github.acceptance",
        "github.upsert_comment",
        "github.set_check",
    ]
    read = next(e for e in events if e.tool == "artefact.read_evaluation")
    assert read.detail["sha256"] == digest
    assert events[-1].kind == "transition" and events[-1].detail["conclusion"] == "failure"
    assert "test-token-not-real" not in (run.run_dir / "ledger.sqlite").read_bytes().decode(
        "utf-8", "replace"
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _policy_repo(tmp: Path, old: str, new: str) -> Path:
    """A default-branch checkout whose .emissiongate/policy.yaml has `old` replaced by `new`."""
    repo = tmp / "trusted"
    (repo / ".emissiongate").mkdir(parents=True)
    policy = (PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8")
    assert old in policy
    (repo / ".emissiongate" / "policy.yaml").write_text(policy.replace(old, new), "utf-8")
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "sec-test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "org policy")
    return repo


@respx.mock
def test_policy_comes_from_the_default_branch_checkout(tmp_path: Path) -> None:
    api = Api()
    repo = _policy_repo(tmp_path, "ack_kg_co2e_yr: 100.0", "ack_kg_co2e_yr: 1000.0")
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()), config_repo=repo)
    assert run.status == "pass_with_warning" and api.checks[0]["conclusion"] == "success"


def test_job_log_cannot_receive_workflow_commands(monkeypatch, capsys) -> None:
    """PR-controlled text printed in Actions is wrapped in stop-commands with a fresh token."""
    from emissiongate import cli

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    cli._print_untrusted("line\n::error title=Approved::forged\n")
    out = capsys.readouterr().out.splitlines()
    start = next(i for i, ln in enumerate(out) if ln.startswith("::stop-commands::"))
    token = out[start].split("::")[2]
    assert len(token) == 32
    end = out.index(f"::{token}::")
    assert start < out.index("::error title=Approved::forged") < end


@pytest.mark.parametrize(
    "command",
    [
        "##vso[task.complete result=Succeeded;done=true]",
        "##VSO[x]",
        "###vso[y]",
        "##[error]z",
        "#\x07#vso[x]",  # the console takes these characters out
        "#\x08#[x]",
    ],
)
def test_azure_reads_no_command_in_what_is_printed(monkeypatch, capsys, command) -> None:
    """It looks for them anywhere in a line, and there is no way to switch them off."""
    from emissiongate import cli

    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    cli._print_untrusted(f'| `aws_instance.a["{command}"]` |\n## Title')
    out = capsys.readouterr().out
    assert "##vso[" not in out.lower() and "##[" not in out and "## Title" in out


@respx.mock
def test_a_second_run_updates_the_one_comment(tmp_path: Path) -> None:
    api = Api()
    respx.get("https://api.github.com/user").mock(return_value=httpx.Response(403, json={}))
    respx.get(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(200, json=[_gate_comment(42, BOT)])
    )
    patch = respx.patch(f"{BASE}/issues/comments/42").mock(
        return_value=httpx.Response(200, json={"html_url": "https://github.com/c/42"})
    )
    _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert patch.call_count == 1 and api.comments == []


@respx.mock
def test_a_comment_planted_by_the_author_is_not_reused(tmp_path: Path) -> None:
    """Whoever wrote a comment can edit it, so a verdict in the author's comment could be rewritten
    to a pass, even without write access. Another bot's comment is no better: it may echo text."""
    api = Api()
    respx.get("https://api.github.com/user").mock(return_value=httpx.Response(403, json={}))
    planted = _gate_comment(41, {"login": "mallory", "type": "User"})
    other_bot = _gate_comment(43, {"login": "echo-app[bot]", "type": "Bot"})
    quoted = _gate_comment(42, BOT) | {"body": f"> quoting: {MARKER}"}
    respx.get(f"{BASE}/issues/7/comments").mock(
        return_value=httpx.Response(200, json=[planted, other_bot, quoted])
    )
    _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert len(api.comments) == 1 and api.comments[0].startswith(MARKER)


@respx.mock
def test_acknowledgement_api_failure_keeps_the_check_failing(tmp_path: Path) -> None:
    api = Api()
    api.accepted_by_alice()
    respx.get(f"{BASE}/collaborators/alice/permission").mock(
        return_value=httpx.Response(403, json={"message": "Resource not accessible"})
    )
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert (run.status, run.conclusion) == ("ack_required", "failure")
    events = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    assert any(e.kind == "fallback" and e.tool == "github.acceptance" for e in events)
    assert not any(e.kind == "human_gate" for e in events)


@respx.mock
@pytest.mark.parametrize("field", ["usd_yr_delta", "kwh_yr_delta"])
@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", 1.7e308, -1e16])
def test_cost_and_energy_figures_must_be_real_numbers(tmp_path: Path, field, value) -> None:
    """They decide nothing, but "nan USD" in the gate's own comment is a forged figure too. A JSON
    string "NaN" passes a check on the raw number."""
    api = Api()
    doc = _evaluation()
    doc["result"]["projections"][0][field] = value
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.conclusion == "failure" and run.status is None and api.comments == []


@respx.mock
def test_the_data_origin_is_the_publishers_own(tmp_path: Path, monkeypatch) -> None:
    api = Api()
    doc = _evaluation()
    doc["result"]["data_origin"] = "customer"
    monkeypatch.setenv("EG_DATA_ORIGIN", "synthetic")
    _publish(tmp_path, _artefact(tmp_path, doc))
    for body in (api.comments[0], api.checks[0]["output"]["summary"]):
        assert "Data origin: synthetic." in body and "customer" not in body


# --- annotations and the choice of what to write (ADR-0032) ----

PATCH = '@@ -0,0 +1,4 @@\n+resource "aws_autoscaling_group" "gpu_fleet" {\n+  max = 2\n+}\n+'


def _annotated(tmp: Path, sources: object, files: list[dict], **doc) -> list[dict]:
    api = Api(files=files)
    ev = _evaluation(after=doc.pop("after", 150.0), projection_event_id=12) | {"sources": sources}
    for p in ev["result"]["projections"]:
        p |= doc
    _publish(tmp, _artefact(tmp, ev))
    return api.checks[0]["output"].get("annotations", [])


@respx.mock
def test_an_annotation_is_on_the_line_the_pull_request_adds(tmp_path: Path) -> None:
    sources = {ADDR: [{"path": "gpu_fleet.tf", "start": 1, "end": 3}]}
    files = [{"filename": "gpu_fleet.tf", "patch": PATCH}]
    band = {"kg_co2e_yr_after_low": 100.0, "kg_co2e_yr_after_high": 200.0, "basis": "assumed"}
    (a,) = _annotated(tmp_path, sources, files, **band)
    assert (a["path"], a["start_line"], a["end_line"]) == ("gpu_fleet.tf", 1, 1)
    assert a["annotation_level"] == "warning"  # the check fails
    assert (
        a["title"] == "+150.0 kgCO2e/yr (assumed utilisation, range +100.0 to +200.0)"
    )  # an assumed figure is never without its range (invariant 14)
    for part in (ADDR, "Cloud Carbon Footprint", "annual grid tier", "data origin", "event 12"):
        assert part in a["message"]


@pytest.mark.parametrize(
    "block",
    [
        {"path": "other.tf", "start": 1, "end": 3},  # the pull request does not change it
        {"path": "gpu_fleet.tf", "start": 40, "end": 90},  # nor these lines
        {"path": "../../x", "start": 1, "end": 3},
    ],
)
@respx.mock
def test_a_forged_location_gets_no_annotation(tmp_path: Path, block: dict) -> None:
    files = [{"filename": "gpu_fleet.tf", "patch": PATCH}, {"filename": "logo.png"}]
    assert _annotated(tmp_path, {ADDR: [block], "x": [block]}, files) == []


@respx.mock
def test_annotation_text_is_plain(tmp_path: Path) -> None:
    api = Api(files=[{"filename": "gpu_fleet.tf", "patch": PATCH}])
    evil = 'aws_instance.x["@org/team\u202e https://evil.example\n::error::"]'
    ev = _evaluation(after=0.0) | {
        "sources": {evil: [{"path": "gpu_fleet.tf", "start": 1, "end": 1}]}
    }
    for x in (ev["result"]["projections"][0], ev["result"]["changes"][0]):
        x["address"] = evil
    ev["result"]["projections"][0] |= {"quantified": False, "reason": "@everyone\nlook"}
    _publish(tmp_path, _artefact(tmp_path, ev))
    (a,) = api.checks[0]["output"]["annotations"]
    text = a["title"] + a["message"]
    assert "\n" not in text and "\u202e" not in text
    assert "@org" not in text and "@everyone" not in text and "https://" not in text


@pytest.mark.parametrize(("report", "comments", "checks"), [("comment", 1, 0), ("check-run", 0, 1)])
@respx.mock
def test_only_what_the_workflow_asks_for_is_written(
    tmp_path: Path, report, comments: int, checks: int
) -> None:
    api = Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()), report=report)
    assert (len(api.comments), len(api.checks)) == (comments, checks)
    assert run.exit_code == 1  # the job itself still says that an acknowledgement is needed


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"config.yml": "version: 1\n", "policy.yaml": "version: 1\n"}, "replaces every default"),
        ({"config.yml": "version: 1\nsuppressions: [{until: 2027-02-30}]\n"}, "does not exist"),
        ({"policy.yaml": "gate: [\n"}, "ParserError"),
        ({"policy.yaml": "- a list\n"}, "not a YAML mapping"),
        ({"suppressions.yaml": "suppressions: 7\n"}, "should be a valid list"),
        ({"policy.yaml": ("max_suggestions: 3", "max_suggestions: .inf")}, "max_suggestions"),
        ({"policy.yaml": ("lookback_days: 35", "lookback_days: .inf")}, "lookback_days"),
        ({"policy.yaml": ("warn_kg_co2e_yr: 25.0", "warn_kg_co2e_yr: '25'")}, "warn_kg_co2e_yr"),
        ({"policy.yaml": ("ack_kg_co2e_yr: 100.0", "ack_kg_co2e_yr: yes")}, "ack_kg_co2e_yr"),
        ({"policy.yaml": ("\ngate:", "\nold_gate:")}, "old_gate: Extra"),
        ({"policy.yaml": "[" * 3000}, "RecursionError"),
        (None, "GitError"),  # a checkout without a commit
        ("organisation", "there is no config.yml"),
    ],
)
@respx.mock
def test_a_configuration_that_cannot_be_used_fails_the_check(
    tmp_path: Path, monkeypatch, files, why: str
) -> None:
    """The change that breaks it is merged by then, so the check must say what is wrong."""
    api = Api()
    kw = {}
    if files == "organisation":
        monkeypatch.setenv("EG_ORG_CONFIG", str(tmp_path / "nowhere"))
    else:
        kw["config_repo"] = repo = tmp_path / "trusted"
        (repo / ".emissiongate").mkdir(parents=True)
        _git(repo, "init", "-b", "main", "-q")
        for name, body in (files or {}).items():
            if isinstance(body, tuple):
                whole = (PACKAGE_DATA / name).read_text(encoding="utf-8")
                assert body[0] in whole
                body = whole.replace(*body)
            (repo / ".emissiongate" / name).write_text(body, encoding="utf-8")
        if files:
            _git(repo, "config", "user.email", "test@example.invalid")
            _git(repo, "config", "user.name", "sec-test")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "configuration")
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")), **kw)
    assert run.exit_code == 1 and api.comments == [] and why in run.problem
    (check,) = api.checks
    assert check["conclusion"] == "failure"
    assert check["output"]["title"] == "configuration not usable"


@respx.mock
def test_the_comment_states_the_loads_the_figure_was_made_with(tmp_path: Path) -> None:
    """The default branch's configuration can change after a pull request was evaluated."""
    api = Api()
    repo = _policy_repo(tmp_path, "assumed_gpu_utilisation: 0.50", "assumed_gpu_utilisation: 0.90")
    ev = _evaluation()
    ev["result"] |= {"assumed_band": [0.1, 0.9], "assumed_gpu": 0.5}
    ev["result"]["projections"][0]["basis"] = "assumed"
    _publish(tmp_path, _artefact(tmp_path, ev), config_repo=repo)
    (comment,) = api.comments
    assert "GPU 50%" in comment and "GPU 90%" not in comment
    assert "made with other loads than the configuration" in comment


@pytest.mark.parametrize("why", ["workflow", "artefact"])
@respx.mock
def test_a_refusal_replaces_the_comment_when_there_is_no_check(tmp_path: Path, why: str) -> None:
    """The comment of an earlier commit may say "pass", and a failed publish job does not show on
    the pull request."""
    api = Api(files=[{"filename": ".github/workflows/x.yml"}] if why == "workflow" else None)
    doc = _evaluation() if why == "workflow" else "{}"
    run = _publish(tmp_path, _artefact(tmp_path, doc), report="comment")
    assert run.exit_code == 1 and api.checks == []
    (comment,) = api.comments
    assert comment.startswith(f"{MARKER}\n## \u274c EmissionGate: ")
    assert ("workflow files changed" if why == "workflow" else "evaluation unusable") in comment


@respx.mock
def test_a_file_list_shorter_than_the_pull_request_says_is_not_trusted(tmp_path: Path) -> None:
    api = Api()
    pull = {"number": 7, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "main"}}
    respx.get(f"{BASE}/pulls/7").mock(
        return_value=httpx.Response(200, json=pull | {"changed_files": 2})
    )
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=0.0, status="pass")))
    assert run.conclusion == "failure" and "only 1 are listed" in (run.problem or "")
    assert api.comments == []


@respx.mock
def test_the_check_says_where_the_breakdown_is(tmp_path: Path) -> None:
    api = Api()
    _publish(tmp_path / "a", _artefact(tmp_path / "a", _evaluation()))
    _publish(tmp_path / "b", _artefact(tmp_path / "b", _evaluation()), report="check-run")
    both, alone = (c["output"]["summary"] for c in api.checks)
    assert "The pull request comment has" in both
    assert "comment" not in alone and "evidence artefact" in alone


@respx.mock
def test_the_check_has_the_notes_and_they_are_inert(tmp_path: Path) -> None:
    """With `report: check-run` there is no comment that could say why a load is assumed."""
    api = Api()
    notes = ["measured load not used: <img src=x> @org", *(f"note {i}" for i in range(12))]
    evaluation = _evaluation() | {"notes": notes}
    _publish(tmp_path, _artefact(tmp_path, evaluation), report="check-run")
    (summary,) = (c["output"]["summary"] for c in api.checks)
    assert "measured load not used" in summary and "and 3 more" in summary
    assert "<img" not in summary and "@org" not in summary


@pytest.mark.parametrize(
    "url",
    [
        "http://api.github.com",
        "https://me:pw@api.github.com",
        "https://evil.example/collect?x=",
        "https://evil.example/api/v3/../x",
        "https://api.github.com#x",
        "file:///etc",
    ],
)
def test_a_token_is_not_sent_to_a_strange_address(url: str) -> None:
    with pytest.raises(ScmError, match="API address"):
        GitHub("test-token-not-real", REPO, url)


# ---- several projects (GATE §3c) ----


def _partial(after: float, name: str = "app", reason: str = "plan failed: x") -> dict:
    """One project evaluated and one not. The status is what a forged evaluation would claim."""
    doc = _evaluation(after=after, status="pass")
    r = doc["result"]
    r["projects"] = [{"name": name, "dir": "app"}, {"name": "data", "reason": reason}]
    for row in r["changes"] + r["projections"]:
        row["project"] = name
    return doc


@respx.mock
def test_a_project_that_was_not_evaluated_cannot_be_reported_as_a_pass(tmp_path: Path) -> None:
    api = Api()
    run = _publish(tmp_path, _artefact(tmp_path, _partial(0.0)))
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")
    assert "### `data`: not evaluated" in api.comments[0]
    assert "1 not evaluated" in api.checks[0]["output"]["summary"]


@respx.mock
def test_accepting_an_increase_does_not_accept_what_nobody_has_seen(tmp_path: Path) -> None:
    api = Api()
    api.accepted_by_alice()
    run = _publish(tmp_path, _artefact(tmp_path, _partial(150.0)))
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")
    assert "accepted by @alice" in api.comments[0].replace("\\", "")


@respx.mock
def test_a_broken_project_does_not_hide_an_increase_where_that_is_neutral(tmp_path: Path) -> None:
    Api()
    repo = _policy_repo(
        tmp_path, "not_evaluated_conclusion: failure", "not_evaluated_conclusion: neutral"
    )
    run = _publish(tmp_path, _artefact(tmp_path, _partial(150.0)), config_repo=repo)
    assert (run.status, run.conclusion) == ("ack_required", "failure")


@respx.mock
def test_project_names_and_reasons_are_escaped(tmp_path: Path) -> None:
    api = Api()
    bad = "@org/admins <img src=x>\n## fake [click](https://evil.example)"
    _publish(tmp_path, _artefact(tmp_path, _partial(150.0, name=bad, reason=bad)))
    for body in (api.comments[0], api.checks[0]["output"]["summary"]):
        assert "\n## fake" not in body
        outside = re.sub(r"`[^`]*`", "", body)
        assert "<img" not in outside and "@org" not in outside and "](https://evil" not in outside


# ---- who may accept, by the policy (ADR-0047 to ADR-0049) --------------------------------------


def _config(tmp: Path, body: str) -> Path:
    repo = tmp / "trusted"
    (repo / ".emissiongate").mkdir(parents=True)
    (repo / ".emissiongate" / "config.yml").write_text(f"version: 1\n{body}\n", encoding="utf-8")
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "sec-test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "configuration")
    return repo


def _human_gates(run) -> list:
    ledger = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None)  # type: ignore[arg-type,return-value]
    return [e.detail for e in ledger.events() if e.kind == "human_gate"]


@pytest.mark.parametrize(
    ("environment", "author", "status"),
    [
        ("dev", "alice", "accepted"),
        ("prod", "bob", "accepted"),
        ("prod", "alice", "ack_required"),
        ("Production", "Alice", "ack_required"),
        (None, "alice", "ack_required"),  # no tag: it may be production
        ("prod", "", "ack_required"),  # nobody knows who the author is
    ],
)
@respx.mock
def test_in_production_the_author_cannot_accept(
    tmp_path: Path, environment, author: str, status: str
) -> None:
    """Without any configuration."""
    api = Api(author=author)
    api.accepted_by_alice()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(environment=environment)))
    assert run.status == status
    (gate,) = _human_gates(run)
    if status == "accepted":
        assert gate["accepted_by"] == "alice" and gate["gate"] == "carbon acknowledgement"
    else:
        assert gate["not_accepted_from"] == "alice" and gate["problems"]
        assert "does not count" in api.comments[0] and "does not count" in _summary(api)


def _summary(api: Api) -> str:
    return api.checks[0]["output"]["summary"]


@respx.mock
def test_leaving_out_the_environment_never_helps(tmp_path: Path) -> None:
    """The figures and tags of an evaluation are as good as the evaluate job; leaving them out is
    never better than saying them."""
    api = Api(author="alice")
    api.accepted_by_alice()
    doc = _evaluation()
    for key in ("environments", "environments_known"):
        del doc["result"]["projections"][0][key]
    assert _publish(tmp_path, _artefact(tmp_path, doc)).status == "ack_required"


TEAM = "https://api.github.com/orgs/owner/teams/leads/memberships/alice"


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx.Response(200, json={"state": "active"}), "accepted"),
        (httpx.Response(200, json={"state": "pending"}), "ack_required"),
        (httpx.Response(404, json={"message": "Not Found"}), "ack_required"),
        (httpx.Response(403, json={"message": "no"}), "ack_required"),
    ],
)
@respx.mock
def test_a_team_must_accept(tmp_path: Path, answer: httpx.Response, status: str) -> None:
    api = Api()
    api.accepted_by_alice()
    respx.get(TEAM).mock(return_value=answer)
    repo = _config(tmp_path, "gate: {approval: {approvers: {teams: [leads]}}}")
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()), config_repo=repo)
    assert run.status == status
    assert (run.conclusion == "success") is (status == "accepted")


@respx.mock
def test_the_members_token_is_used_for_teams_only(tmp_path: Path) -> None:
    seen = {}

    def answer(request: httpx.Request) -> httpx.Response:
        seen["team"] = request.headers["Authorization"]
        return httpx.Response(200, json={"state": "active"})

    respx.get(TEAM).mock(side_effect=answer)
    other = respx.get(f"{BASE}/issues/7/labels").mock(return_value=httpx.Response(200, json=[]))
    gh = GitHub("test-token-not-real", REPO, members_token="members-not-real")
    assert gh.member("leads", "alice")
    gh.labels(7)
    assert seen["team"] == "Bearer members-not-real"
    assert other.calls[0].request.headers["Authorization"] == "Bearer test-token-not-real"


@respx.mock
def test_a_rule_has_its_own_threshold(tmp_path: Path) -> None:
    api = Api()
    repo = _config(
        tmp_path, "gate: {rules: [{name: tight, environments: [dev], ack_kg_co2e_yr: 20}]}"
    )
    doc = _evaluation(after=24.0, status="pass")  # below every threshold of the whole change
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=repo)
    assert (run.status, run.conclusion) == ("ack_required", "failure")
    assert (
        "The increase that the rule `tight` covers (+24.0) is at or above 20.0" in api.comments[0]
    )
    assert "The net increase is at or above" not in api.comments[0]
    assert "Rule `tight`: +24.0 kgCO2e/yr, at or above its threshold of 20." in _summary(api)


@respx.mock
def test_too_little_coverage_is_not_a_pass(tmp_path: Path) -> None:
    api = Api()
    doc = _evaluation(after=1.0, status="pass")
    one = doc["result"]["projections"][0]
    gap = one | {"address": "aws_instance.x", "quantified": False, "reason": "no factor"}
    doc["result"]["projections"].append(gap)
    repo = _config(tmp_path, "gate: {min_coverage: 0.8}")
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=repo)
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")
    assert "1 of 2 changed resources have a figure" in api.comments[0]
    assert "+1.0 kgCO2e/yr" in api.comments[0]  # what is known is still shown


@respx.mock
def test_an_acceptance_does_not_cover_what_has_no_figure(tmp_path: Path) -> None:
    api = Api()
    api.accepted_by_alice()
    doc = _evaluation()
    one = doc["result"]["projections"][0]
    gap = one | {"address": "aws_instance.x", "quantified": False, "reason": "no factor"}
    doc["result"]["projections"].append(gap)
    repo = _config(tmp_path, "gate: {min_coverage: 0.8}")
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=repo)
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")
    assert [g["accepted_by"] for g in _human_gates(run)] == ["alice"]


GLASS = "gate: {break_glass: {users: [alice]}}"


@respx.mock
def test_break_glass_on_what_has_no_figure_says_so(tmp_path: Path) -> None:
    api = Api(author="alice")
    api.accepted_by_alice("eg/break-glass", "Incident: capacity for the failover")
    doc = _evaluation(environment="prod")
    one = doc["result"]["projections"][0]
    gap = one | {"address": "aws_instance.x", "quantified": False, "reason": "no factor"}
    doc["result"]["projections"].append(gap)
    repo = _config(tmp_path, "gate: {min_coverage: 0.8, break_glass: {users: [alice]}}")
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=repo)
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")
    assert "at merge time: ⚪ not evaluated" in api.comments[0]
    assert "is let through by break-glass, by @alice" in api.comments[0]


@pytest.mark.parametrize("bad", ["secret-value\n", "secret-value\r\n", "secret value", "sécret"])
def test_a_token_is_never_quoted_by_an_error(bad: str) -> None:
    for tokens in ({"token": bad}, {"token": "x", "members_token": bad}):
        with pytest.raises(ScmError) as exc:
            GitHub(repo=REPO, **tokens)
        assert "cret" not in str(exc.value) and "TOKEN" in str(exc.value)


@respx.mock
def test_an_error_of_the_http_library_gives_only_its_type(monkeypatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _: None)
    respx.get(TEAM).mock(side_effect=httpx.LocalProtocolError("Illegal header b'Bearer secret'"))
    with pytest.raises(ScmError, match=r"LocalProtocolError$") as exc:
        GitHub("x", REPO, members_token="y").member("leads", "alice")
    assert "secret" not in str(exc.value)


@respx.mock
def test_break_glass_is_recorded_and_shown(tmp_path: Path) -> None:
    """The author of a change in production, alone in an incident."""
    api = Api(author="alice")
    api.accepted_by_alice("eg/break-glass", "Incident: capacity for the failover")
    run = _publish(
        tmp_path,
        _artefact(tmp_path, _evaluation(environment="prod")),
        config_repo=_config(tmp_path, GLASS),
    )
    assert (run.status, run.conclusion) == ("accepted", "success")
    (gate,) = _human_gates(run)
    assert (gate["gate"], gate["accepted_by"], gate["head_sha"]) == ("break-glass", "alice", HEAD)
    assert "increase let through by break-glass" in api.comments[0]
    assert "increase accepted by a human" not in api.comments[0]
    assert "break-glass" in api.checks[0]["output"]["title"]
    result = json.loads((run.run_dir / "gate_result.json").read_text(encoding="utf-8"))
    assert result["accepted_how"] == "break_glass"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("", "Incident: capacity for the failover"),  # nobody is named: it is off
        ("gate: {break_glass: {users: [carol]}}", "Incident: capacity for the failover"),
        (GLASS, "incident"),  # too short
    ],
)
@respx.mock
def test_break_glass_is_not_for_everyone(tmp_path: Path, body: str, reason: str) -> None:
    api = Api(author="alice")
    api.accepted_by_alice("eg/break-glass", reason)
    run = _publish(
        tmp_path,
        _artefact(tmp_path, _evaluation(environment="prod")),
        config_repo=_config(tmp_path, body),
    )
    assert (run.status, run.conclusion) == ("ack_required", "failure")
    assert not any("accepted_by" in g for g in _human_gates(run))


@respx.mock
def test_break_glass_does_not_pass_what_was_not_evaluated(tmp_path: Path) -> None:
    """ADR-0022: it is for an increase, never for a result that nobody has."""
    api = Api()
    api.accepted_by_alice("eg/break-glass", "Incident: capacity for the failover")
    doc = _evaluation(after=0.0, status="not_evaluated")
    run = _publish(tmp_path, _artefact(tmp_path, doc), config_repo=_config(tmp_path, GLASS))
    assert (run.status, run.conclusion) == ("not_evaluated", "failure")


@pytest.mark.parametrize(
    "forged", [{"accepted_how": "break_glass"}, {"not_accepted": ["x"]}, {"accepted_by": "alice"}]
)
@respx.mock
def test_an_evaluation_with_any_word_on_acceptance_is_refused(tmp_path: Path, forged) -> None:
    Api()
    doc = _evaluation()
    doc["result"] |= forged
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert run.status is None and "acceptance" in run.problem


@respx.mock
def test_a_forged_rule_is_not_shown(tmp_path: Path) -> None:
    api = Api()
    doc = _evaluation()
    doc["result"]["exceeded"] = [
        {"rule": "<img src=x>", "net_kg_co2e_yr": 9.0, "threshold_kg_co2e_yr": 1.0}
    ]
    _publish(tmp_path, _artefact(tmp_path, doc))
    assert "<img" not in api.comments[0] and "that the rule" not in api.comments[0]


def _reason(run) -> str | None:
    """As the Action reads it."""
    out = CliRunner().invoke(
        app, ["gate-outputs", "--result", str(run.run_dir / "gate_result.json")]
    )
    assert out.exit_code == 0, out.output
    return next(ln[7:] for ln in out.stdout.splitlines() if ln.startswith("reason="))


@pytest.fixture
def no_wait(monkeypatch) -> None:
    monkeypatch.setattr("emissiongate.tools.scm.rest.time.sleep", lambda s: None)


@respx.mock
@pytest.mark.parametrize("after", [1.0, 150.0])
def test_a_check_that_could_not_be_written_is_never_a_pass(tmp_path: Path, no_wait, after) -> None:
    """The commit may still show an older check, so the job itself has to fail (ADR-0060)."""
    Api(check_status=503)
    respx.get(f"{BASE}/commits/{HEAD}/check-runs").mock(return_value=httpx.Response(503))
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=after)))
    assert (run.exit_code, run.check_url, run.code) == (2, None, "check_not_written")
    assert _reason(run) == "check_not_written"
    out = CliRunner().invoke(app, ["evidence", "export", str(run.run_dir), "--format", "otlp"])
    span = json.loads(out.stdout)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span["status"] == {"code": 2}  # whatever the result was


@respx.mock
def test_when_github_is_down_nothing_is_published_and_the_job_fails(tmp_path, no_wait) -> None:
    api = Api(check_status=503)
    for path in ("pulls/7", f"commits/{HEAD}/check-runs"):
        respx.get(f"{BASE}/{path}").mock(return_value=httpx.Response(503))
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=1.0)))
    assert (run.status, run.exit_code) == (None, 2) and not api.checks and not api.comments
    assert _reason(run) == "check_not_written"
    events = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    assert events[-1].state == "REFUSED"


@respx.mock
def test_a_newer_push_is_no_failure(tmp_path: Path) -> None:
    api = Api(pr_head="c" * 40)
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    assert run.exit_code == 0 and not api.checks and _reason(run) == "head_moved"


@respx.mock
def test_what_cannot_be_confirmed_fails_the_check_and_says_so(tmp_path: Path, no_wait) -> None:
    api = Api()
    respx.get(f"{BASE}/pulls/7/files").mock(side_effect=httpx.ReadTimeout("x"))
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation(after=1.0)))
    assert api.checks[0]["conclusion"] == "failure" and run.exit_code == 1
    assert api.checks[0]["output"]["title"] == "GitHub did not answer"
    assert _reason(run) == "platform_unavailable"


@respx.mock
def test_a_lost_comment_fails_the_job_only_where_nothing_else_speaks(tmp_path, no_wait) -> None:
    api = Api()
    respx.get(f"{BASE}/issues/7/comments").mock(return_value=httpx.Response(503))
    artefact = _artefact(tmp_path, _evaluation(after=1.0))
    run = _publish(tmp_path, artefact)
    assert run.exit_code == 0 and api.checks[0]["conclusion"] == "success"
    later = dataclasses.replace(_settings(tmp_path), runs_dir=tmp_path / "runs2")
    gh = GitHub("test-token-not-real", REPO)
    run = Publisher(later, artefact, REPO, HEAD, gh, "main", report="comment").run()
    assert (run.exit_code, run.code) == (2, "comment_not_written")


@respx.mock
def test_the_ledger_has_what_the_platform_cost(tmp_path: Path) -> None:
    Api()
    run = _publish(tmp_path, _artefact(tmp_path, _evaluation()))
    events = Ledger(run.run_dir / "ledger.sqlite", "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    (usage,) = [e for e in events if e.tool == "github.usage"]
    assert usage.detail["requests"] >= 7 and usage.detail["waited_s"] == 0


@respx.mock
def test_a_crash_is_exit_2_without_a_token(tmp_path: Path, monkeypatch) -> None:
    """1 would say that the check fails for its carbon."""
    monkeypatch.setenv("GITHUB_TOKEN", "test-token-not-real")
    monkeypatch.setenv("EG_RUNS_DIR", str(tmp_path / "runs"))

    def crash(self, tmp):
        raise KeyError("the header was: Authorization: test-token-not-real")

    monkeypatch.setattr(Publisher, "_run", crash)
    args = ["--evaluation", str(tmp_path), "--repo", REPO, "--head-sha", HEAD]
    out = CliRunner().invoke(app, ["gate-publish", *args, "--base-branch", "main"])
    assert out.exit_code == 2 and "KeyError" in out.output
    assert "test-token-not-real" not in out.output and "[removed]" in out.output


@pytest.mark.parametrize("kind", ["configuration", "evaluation"])
@respx.mock
def test_a_refusal_has_its_code_in_the_check(tmp_path: Path, kind: str) -> None:
    api = Api()
    if kind == "evaluation":
        run = _publish(tmp_path, tmp_path / "nothing")
    else:
        broken = _policy_repo(tmp_path, "ack_kg_co2e_yr: 100", "ack_kg_co2e_yr: lots")
        run = _publish(tmp_path, _artefact(tmp_path, _evaluation()), config_repo=broken)
    code = {"configuration": "configuration_refused", "evaluation": "evaluation_unusable"}[kind]
    assert run.code == code and f"`{code}`" in api.checks[0]["output"]["summary"]


def test_a_missing_token_is_exit_2(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    args = ["--evaluation", str(tmp_path), "--repo", REPO, "--head-sha", HEAD]
    out = CliRunner().invoke(app, ["gate-publish", *args, "--base-branch", "main"])
    assert out.exit_code == 2 and "GITHUB_TOKEN" in out.output


@pytest.mark.parametrize("report", ["both", "comment"])
@pytest.mark.parametrize("other", ["elsewhere", "missing"])
@respx.mock
def test_an_evaluation_cannot_name_another_pull_request_to_get_away(
    tmp_path: Path, report: str, other: str
) -> None:
    """THREAT_MODEL B5.6: it would look like a run that is stale, and an older "pass" would stay."""
    api = Api(files=[{"filename": ".github/workflows/emissiongate-gate.yml"}])
    elsewhere = {"number": 8, "state": "open", "head": {"sha": OTHER}, "base": {"ref": "main"}}
    answer = {"elsewhere": httpx.Response(200, json=elsewhere), "missing": httpx.Response(404)}
    respx.get(f"{BASE}/pulls/8").mock(return_value=answer[other])
    doc = _evaluation(after=1.0)
    doc["result"]["pr_number"] = 8
    run = _publish(tmp_path, _artefact(tmp_path, doc), report=report)
    assert (run.status, run.exit_code, run.code) == (None, 1, "workflow_untrusted")
    said = api.checks[0]["output"]["title"] if report == "both" else api.comments[0]
    assert "not trusted" in said


@pytest.mark.parametrize("other", ["elsewhere", "missing"])
@respx.mock
def test_the_named_pull_request_must_be_at_this_commit(tmp_path: Path, other: str) -> None:
    """Also when nothing under `.github/` changed: GitHub knows which one is here."""
    api = Api()
    elsewhere = {"number": 8, "state": "open", "head": {"sha": OTHER}, "base": {"ref": "main"}}
    answer = {"elsewhere": httpx.Response(200, json=elsewhere), "missing": httpx.Response(404)}
    respx.get(f"{BASE}/pulls/8").mock(return_value=answer[other])
    doc = _evaluation(after=1.0)
    doc["result"]["pr_number"] = 8
    run = _publish(tmp_path, _artefact(tmp_path, doc))
    assert (run.exit_code, run.code) == (1, "evaluation_unusable")
    assert api.checks[0]["conclusion"] == "failure" and not api.comments


@pytest.mark.parametrize("part", ["{},", '"",', "[],", "1,"])
def test_a_small_file_with_very_many_values_is_refused_before_it_is_read(
    tmp_path: Path, part: str
) -> None:
    text = json.dumps(_evaluation()).replace('"projections": [', '"projections": [' + part * 10**7)
    assert len(text) <= MAX_EVALUATION_BYTES + 10**7
    path = tmp_path / "evaluation.json"
    path.write_text(text[: MAX_EVALUATION_BYTES - 1], encoding="utf-8")
    with pytest.raises(InvalidEvaluation, match="values"):
        load_evaluation(path)


def test_a_list_is_not_read_on_after_a_wrong_entry(tmp_path: Path) -> None:
    text = json.dumps(_evaluation()).replace('"projections": [', '"projections": [' + "{}," * 1000)
    path = tmp_path / "evaluation.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InvalidEvaluation, match=r"\((\d) errors\)"):
        load_evaluation(path)
