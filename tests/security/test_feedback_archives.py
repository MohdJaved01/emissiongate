"""Predictions come in archives that somebody else can have made (THREAT_MODEL B9, GATE §7)."""

from __future__ import annotations

import io
import zipfile
from datetime import timedelta
from pathlib import Path

import deliveries as d
import httpx
import pytest
import respx

from emissiongate.contracts import GatePrediction, PredictionRow
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.evidence import About, EvidenceError
from emissiongate.orchestrator.feedback import run, unpack
from emissiongate.tools.scm import Kept, PullRequest, ScmError
from emissiongate.tools.scm.fixes import GitHubFixes
from emissiongate.tools.scm.github import API

SHA = "a" * 40
PR = PullRequest(7, False, SHA, "main")


def _archive(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


def _kept(tmp_path: Path, status: str = "pass", **changes: object) -> bytes:
    """What `publish` keeps, as an archive: a run with the evaluation beside it."""
    s = d.settings(tmp_path)
    made = GatePrediction.model_validate(
        {
            "repo": d.REPO,
            "pr_number": 7,
            "head_sha": SHA,
            "base_sha": "b" * 40,
            "created_at": d.NOW,
            "factor_version": "synthetic",
            "projections": [],
        }
        | changes
    )
    run_dir = tmp_path / "made" / "a-publish-run"
    ledger = Ledger(run_dir / "ledger.sqlite", "a-publish-run", lambda: d.NOW)
    ledger.append(state="DONE", kind="decision")
    (run_dir / "evaluation").mkdir()
    evidence.write(run_dir / "evaluation" / "prediction.json", made)
    evidence.seal(ledger, "publish", s, d.NOW, About(status))
    files = [p for p in run_dir.rglob("*") if p.is_file()]
    return _archive({p.relative_to(run_dir.parent).as_posix(): p.read_bytes() for p in files})


def _host(raw: bytes, event: str = "workflow_run", expired: bool = False) -> d.Host:
    host = d.Host(Path(), merges=[PR])
    host.kept = {
        "emissiongate-gate-7": [
            (Kept(1, False, 100, SHA), "pull_request", b""),
            (Kept(2, False, 90, "c" * 40), "pull_request", b""),  # of an earlier commit
        ],
        "emissiongate-publish-100": [(Kept(3, expired, 200, "d" * 40), event, raw)],
        "emissiongate-publish-90": [(Kept(4, False, 190, "d" * 40), event, b"never read")],
    }
    return host


def _fetch(tmp_path: Path, host: d.Host) -> PredictionRow:
    done = run(
        d.settings(tmp_path),
        d.REPO,
        host,
        90,
        predictions=tmp_path / "got",
        clock=lambda: d.NOW + timedelta(days=1),
    )
    (row,) = done.feedback.predictions
    return row


def test_the_prediction_of_the_merged_commit_is_fetched_once(tmp_path: Path) -> None:
    host = _host(_kept(tmp_path))
    assert _fetch(tmp_path, host).status == "fetched"
    (file,) = (tmp_path / "got").rglob("prediction.json")
    assert GatePrediction.model_validate_json(file.read_bytes()).head_sha == SHA
    host.kept = {}
    assert _fetch(tmp_path, host).status == "here_already"


def test_an_artefact_of_another_workflow_is_not_believed(tmp_path: Path) -> None:
    """A pull request can upload one with any name. The publish workflow is always the default
    branch's, and GitHub says what started it."""
    row = _fetch(tmp_path, _host(_kept(tmp_path), event="pull_request"))
    assert row.status == "no_prediction" and not (tmp_path / "got").exists()


def test_only_the_publish_workflow_is_believed(tmp_path: Path) -> None:
    """Another workflow that follows a run may work with what a pull request wrote."""
    host = _host(_kept(tmp_path))
    host.workflow = ".github/workflows/something-else.yml"
    assert _fetch(tmp_path, host).status == "no_prediction"


@pytest.mark.parametrize("status", ["refused", "not_evaluated", "failed"])
def test_what_publish_refused_is_not_taken(tmp_path: Path, status: str) -> None:
    """It keeps what it refused, as evidence."""
    row = _fetch(tmp_path, _host(_kept(tmp_path, status)))
    assert row.status == "no_prediction" and not (tmp_path / "got").exists()


def test_a_broken_archive_is_only_that_ones_problem(tmp_path: Path) -> None:
    good = _kept(tmp_path)
    middle = len(good) // 3
    for bad in (good[:-30], good[:middle] + b"\0" * 40 + good[middle + 40 :]):
        assert _fetch(tmp_path, _host(bad)).status == "unusable"


def test_an_expired_one_is_said_to_be(tmp_path: Path) -> None:
    assert _fetch(tmp_path, _host(b"", expired=True)).status == "prediction_expired"


@pytest.mark.parametrize("changes", [{"repo": "x/y"}, {"pr_number": 8}, {"head_sha": "b" * 40}])
def test_a_prediction_for_something_else_is_refused(tmp_path: Path, changes: dict) -> None:
    row = _fetch(tmp_path, _host(_kept(tmp_path, **changes)))
    assert row.status == "unusable" and not (tmp_path / "got").exists()


def test_an_archive_that_was_changed_is_refused(tmp_path: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(_kept(tmp_path))) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files["a-publish-run/evaluation/prediction.json"] += b" "
    row = _fetch(tmp_path, _host(_archive(files)))
    assert row.status == "unusable" and "not as it was written" in row.reason


@pytest.mark.parametrize(
    "files",
    [
        {"../x.json": b""},
        {"a/../../x.json": b""},
        {"/etc/x": b""},
        {"C:/x": b""},
        {"a/b\\..\\x": b""},
        {"a/.env": b""},
        {"a/x.json": b"", "b/x.json": b""},
        {"x.json": b""},
        {},
    ],
)
def test_no_name_in_an_archive_leaves_its_directory(tmp_path: Path, files: dict) -> None:
    into = tmp_path / "in" / "to"
    into.mkdir(parents=True)
    with pytest.raises(EvidenceError):
        unpack(_archive(files), into)
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and into not in p.parents]


def test_a_small_archive_with_a_large_file_is_not_unpacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("emissiongate.orchestrator.feedback.MAX_UNPACKED", 1000)
    with pytest.raises(EvidenceError, match="too large"):
        unpack(_archive({"a/x.json": b"0" * 1001}), tmp_path)
    with pytest.raises(EvidenceError, match="cannot be read"):
        unpack(b"not a zip", tmp_path)


@respx.mock
def test_the_token_does_not_go_to_the_storage() -> None:
    """GitHub answers with an address on another host, which has no business with it."""
    host = GitHubFixes("synthetic-token", d.REPO)
    where = respx.get(f"{API}/repos/{d.REPO}/actions/artifacts/3/zip")
    where.respond(302, headers={"location": "https://storage.example.invalid/x?sig=1"})
    there = respx.get("https://storage.example.invalid/x").respond(content=b"zip")
    assert host.download(3) == b"zip"
    assert "authorization" not in there.calls[0].request.headers
    for bad in ("http://storage.example.invalid/x", "file:///etc/passwd", ""):
        where.respond(302, headers={"location": bad})
        with pytest.raises(ScmError):
            host.download(3)
    where.respond(302, headers={"location": "https://storage.example.invalid/x"})
    there.mock(return_value=httpx.Response(302, headers={"location": "https://elsewhere.invalid"}))
    with pytest.raises(ScmError):
        host.download(3)
