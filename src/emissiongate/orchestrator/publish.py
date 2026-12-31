"""Publish step of the split gate (GATE §5, THREAT_MODEL B5). No LLM, no plan, no PR checkout.

The gate runs as two jobs. The evaluate job plans the pull request with no token and writes
`evaluation.json`. This step runs in a separate, privileged job (a `workflow_run` workflow whose
definition comes from the default branch). It never checks out or runs pull-request code, and it
treats the artefact as untrusted data:

- size-capped and validated against `GateEvaluation`, extra fields refused;
- bound to the trusted head SHA and repository from the event, never from the artefact;
- the PR number is checked against the API: the PR's head must be that SHA, or nothing at all is
  published (a required check stays pending);
- a `pull_request` run uses the PR's own workflow files, so a PR that changes anything under
  `.github/` could have forged its evaluation: the check fails closed (the publish workflow also
  requires `workflow_run.path` to be the evaluate workflow);
- NaN, Infinity and negative emissions figures are refused;
- the status is re-derived in `core.verdict` from the projections with this job's own policy, and an
  artefact can never carry an acceptance;
- the comment is re-rendered from the validated data (an artefact's `comment.md` is never read).

It records its own ledger (invariant 8) and publishes a check run named `CHECK_NAME` on the head
SHA, which is the check an organisation makes required. A missing or invalid artefact fails that
check, as a crashed single-job gate did (fail closed, invariant 6).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import secrets
import tempfile
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from emissiongate.agents import reporter
from emissiongate.config import Settings
from emissiongate.contracts import GateEvaluation, NotEvaluated, Refused, RunInputs
from emissiongate.core import approval, locate, replay
from emissiongate.core.consumer import ConfigError
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.judge import accepted
from emissiongate.core.ledger import Ledger
from emissiongate.core.methodology import GATE_VERSIONS, METHODOLOGY_VERSION
from emissiongate.core.verdict import conclusion
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.acceptance import accept
from emissiongate.orchestrator.configuration import trusted_settings
from emissiongate.orchestrator.evidence import About
from emissiongate.orchestrator.gate import record_usage, upsert
from emissiongate.tools.scm import MARKER, Annotation, ChangedFile, PullRequest, Scm, ScmError

STATE = "PUBLISHING"
Report = Literal["both", "comment", "check-run"]
CHECK_NAME = "EmissionGate / carbon"  # part of the compatibility contract (ADR-0021)
MAX_EVALUATION_BYTES = 32 * 1024 * 1024  # 10,000 changed resources need about 7 MB (ADR-0062)
TRUSTED_ONLY = (".github/",)  # a PR that touches these could have rewritten the evaluate job
MAX_FIGURE = 1e15
MAX_PARTS = 2_000_000  # values in an evaluation: small ones need far more memory than bytes
KG_FIELDS = (
    "kg_co2e_yr_before",
    "kg_co2e_yr_after",
    "kg_co2e_yr_after_low",
    "kg_co2e_yr_after_high",
    "kg_co2e_yr_before_low",
    "kg_co2e_yr_before_high",
)
CHANGES = (
    "kwh_yr_delta",
    "usd_yr_delta",
    "kg_co2e_yr_delta_low",
    "kg_co2e_yr_delta_high",
    "kg_co2e_yr_factors_low",
    "kg_co2e_yr_factors_high",
)


def _reject_constant(name: str) -> float:
    raise InvalidEvaluation(f"evaluation.json contains {name}")


def _bounded(text: str) -> int:
    if len(text.lstrip("-")) > 18:
        raise InvalidEvaluation("evaluation.json contains an out-of-range integer")
    return int(text)


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise InvalidEvaluation("evaluation.json contains a non-finite number")
    return value


class InvalidEvaluation(ValueError):
    """The evaluate job's artefact is missing, malformed or not for this commit."""


@dataclass
class PublishRun:
    status: str | None  # None when the evaluation could not be used
    conclusion: str
    comment: str | None
    run_dir: Path
    exit_code: int
    url: str | None = None
    check_url: str | None = None
    problem: str | None = None
    code: NotEvaluated | Refused | None = None


def find_evaluation(artefact: Path) -> Path:
    """The one `evaluation.json` in a downloaded artefact: a file, or a directory one level deep."""
    if artefact.is_file() and not artefact.is_symlink():
        candidates = [artefact]
    elif artefact.is_dir():
        candidates = sorted(artefact.glob("evaluation.json")) + sorted(
            artefact.glob("*/evaluation.json")
        )
    else:
        candidates = []
    if len(candidates) != 1:
        raise InvalidEvaluation(
            f"expected one evaluation.json in the artefact, found {len(candidates)}"
        )
    path = candidates[0]
    if path.is_symlink() or not path.is_file():
        raise InvalidEvaluation("evaluation.json is not a regular file")
    return path


def _check_range(change: float, low: float | None, high: float | None) -> None:
    if (low is None) != (high is None):
        raise InvalidEvaluation("evaluation has half a range")
    if low is not None and high is not None and not low - 0.01 <= change <= high + 0.01:
        raise InvalidEvaluation("evaluation has a change outside its range")


def load_evaluation(path: Path) -> tuple[GateEvaluation, str, int]:
    """(evaluation, sha256 of the file, size in bytes); raises InvalidEvaluation."""
    size = path.stat().st_size
    if size > MAX_EVALUATION_BYTES:
        raise InvalidEvaluation(f"evaluation.json is {size} bytes (limit {MAX_EVALUATION_BYTES})")
    data = path.read_bytes()
    if sum(data.count(c) for c in (b",", b"{", b"[")) > MAX_PARTS:
        raise InvalidEvaluation(f"evaluation.json has more than {MAX_PARTS} values")
    try:
        # NaN or Infinity makes every threshold comparison false, i.e. a pass (THREAT_MODEL B5).
        json.loads(data, parse_constant=_reject_constant, parse_float=_finite, parse_int=_bounded)
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, InvalidEvaluation):
            raise
        raise InvalidEvaluation("evaluation.json is not valid JSON") from exc
    try:
        ev = GateEvaluation.model_validate_json(data)
    except ValidationError as exc:
        raise InvalidEvaluation(
            f"evaluation.json does not match the schema ({exc.error_count()} errors)"
        ) from exc
    r = ev.result
    if r.status == "accepted" or any(
        (r.accepted_by, r.accepted_reason, r.accepted_how, r.not_accepted)
    ):
        raise InvalidEvaluation("an evaluation cannot carry an acceptance")
    if r.methodology_version not in GATE_VERSIONS:
        # Its figures would be explained with rules that did not make them.
        raise InvalidEvaluation("evaluation was made by another version of the gate")
    names = {p.name for p in r.projects}
    if len(names) != len(r.projects) or "" in names:
        raise InvalidEvaluation("evaluation has projects without a name of their own")
    if any(x.project not in (names or {""}) for x in [*r.changes, *r.projections, *r.suggestions]):
        raise InvalidEvaluation("evaluation has a figure for a project it does not list")
    for p in r.projections:
        if any((getattr(p, f) or 0.0) < 0 for f in KG_FIELDS):
            raise InvalidEvaluation("evaluation has a negative emissions figure")
        # Finite numbers can still add up to infinity, and no real figure is near this.
        if any(abs(getattr(p, f) or 0.0) > MAX_FIGURE for f in CHANGES):
            raise InvalidEvaluation("evaluation has an out-of-range figure")
        net = p.kg_co2e_yr_after - p.kg_co2e_yr_before
        _check_range(net, p.kg_co2e_yr_delta_low, p.kg_co2e_yr_delta_high)
        _check_range(net, p.kg_co2e_yr_factors_low, p.kg_co2e_yr_factors_high)
    for g in r.suggestions:
        _check_range(
            g.kg_co2e_yr_delta_vs_head, g.kg_co2e_yr_factors_low, g.kg_co2e_yr_factors_high
        )
    return ev, hashlib.sha256(data).hexdigest(), size


class Publisher:
    def __init__(
        self,
        settings: Settings,
        artefact: Path,
        repo: str,
        head_sha: str,
        scm: Scm,
        base_branch: str,
        pr: int = 0,
        config_repo: Path | None = None,
        config_ref: str = "HEAD",
        report: Report = "both",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.s = settings
        self.artefact = artefact
        self.repo, self.head_sha, self.scm, self.pr = repo, head_sha, scm, pr
        self.base_branch = base_branch
        self.report = report
        self._here: dict[int, PullRequest] = {}  # those the platform names for this commit
        self._files: dict[int, list[ChangedFile]] = {}
        self._nonce = secrets.token_hex(8)  # finds this run's own check again, and no other
        self._unwritten: Refused | None = None  # what the platform did not take
        self.config_repo, self.config_ref = config_repo, config_ref
        self.clock = clock

    def run(self) -> PublishRun:
        # `opened`: the ledger, which `seal` closes, but not after a crash
        with tempfile.TemporaryDirectory(prefix="eg-publish-") as tmp, ExitStack() as opened:
            return self._run(Path(tmp), opened)

    def _seal(
        self,
        ledger: Ledger,
        status: str,
        factors: Factors | None = None,
        pr: int = 0,
        code: NotEvaluated | Refused | None = None,
    ) -> None:
        code = self._unwritten or code
        about = About(status, self.repo, pr or self.pr, self.head_sha, code)
        evidence.seal(ledger, "publish", self.s, self.clock(), about, factors)

    def _exit(self, code: int) -> int:
        """2 when the platform did not take the result: the check then says nothing, or something
        old, and only this job's own result can tell (ADR-0060)."""
        return 2 if self._unwritten else code

    def _refuse(
        self,
        ledger: Ledger,
        run_dir: Path,
        code: Refused,
        problem: str,
        shown: tuple[str, str],
        factors: Factors | None = None,
        pr: int = 0,
    ) -> PublishRun:
        """A check that fails and says why, with no figure and no verdict."""
        title, summary = shown
        check_url = self._check(ledger, "failure", title, f"{summary} (`{code}`)", "REFUSED")
        record_usage(ledger, self.scm, "REFUSED")
        self._seal(ledger, "refused", factors, pr, code)
        return PublishRun(
            None,
            "failure",
            None,
            run_dir,
            self._exit(1),
            None,
            check_url,
            problem,
            self._unwritten or code,
        )

    def _bind(self, ev: GateEvaluation) -> None:
        r = ev.result
        if ev.repo != self.repo:
            raise InvalidEvaluation("evaluation is for a different repository")
        if r.head_sha != self.head_sha:
            raise InvalidEvaluation("evaluation is for a different head commit")
        if r.pr_number <= 0:
            raise InvalidEvaluation("evaluation has no pull request number")
        if self.pr and r.pr_number != self.pr:
            raise InvalidEvaluation("evaluation is for a different pull request")

    def _check(
        self,
        ledger: Ledger,
        outcome: str,
        title: str,
        summary: str,
        state: str,
        annotations: Sequence[Annotation] = (),
    ) -> str | None:
        if self.report == "comment":  # the workflow's choice
            if state == "REFUSED":
                self._say_refused(ledger, title, summary)
            return None
        try:
            url = self.scm.set_check(
                self.head_sha,
                CHECK_NAME,
                outcome,
                title,
                summary,
                annotations,
                run_id=f"{ledger.run_id}-{self._nonce}",
            )
        except ScmError as exc:
            self._unwritten = "check_not_written"
            # No check run: a required check stays pending, so the PR stays blocked (fail closed).
            ledger.append(
                state=state,
                kind="fallback",
                agent="reporter",
                tool=f"{self.scm.kind}.set_check",
                detail={"reason": str(exc)[:300], "code": exc.code, "conclusion": outcome},
            )
            return None
        ledger.append(
            state=state,
            kind="tool_call",
            agent="reporter",
            tool=f"{self.scm.kind}.set_check",
            detail={
                "head_sha": self.head_sha,
                "conclusion": outcome,
                "annotations": len(annotations),
            },
        )
        return url

    def _say_refused(self, ledger: Ledger, title: str, summary: str) -> None:
        """Without a check, a refusal replaces the comment: the one an earlier commit left may say
        "pass". The pull requests are the ones the platform names for this commit, because an
        evaluation that was refused names none."""
        try:
            pulls = [
                p
                for p in self.scm.commit_pulls(self.head_sha)
                if p.open and p.head_sha == self.head_sha
            ]
        except ScmError as exc:
            self._unwritten = "comment_not_written"
            ledger.append(
                state="REFUSED",
                kind="fallback",
                agent="reporter",
                tool=f"{self.scm.kind}.commit_pulls",
                detail={"reason": str(exc)[:300], "code": exc.code},
            )
            return
        for p in pulls:
            body = f"{MARKER}\n## ❌ EmissionGate: {title}\n\n{summary}\n"
            if upsert(ledger, self.scm, p.number, body, "REFUSED") is None:
                self._unwritten = "comment_not_written"

    def _pull(self, ledger: Ledger, pr: int) -> PullRequest | ScmError:
        """The pull request, or why it could not be read (ledgered either way)."""
        try:
            pull = self.scm.pull(pr)
        except ScmError as exc:
            ledger.append(
                state=STATE,
                kind="fallback",
                agent="reporter",
                tool=f"{self.scm.kind}.pull",
                detail={"pr": pr, "reason": str(exc)[:300], "code": exc.code},
            )
            return exc
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool=f"{self.scm.kind}.pull",
            detail={
                "pr": pr,
                "head_matches": pull.head_sha == self.head_sha,
                "base_ref": pull.base_ref[:100],
            },
        )
        return pull

    def _files_problem(self, ledger: Ledger, pull: PullRequest) -> tuple[Refused, str] | None:
        """Why this PR could have rewritten its evaluate job (it changes `.github/`), or None."""
        pr = pull.number
        try:
            files = self.scm.pull_files(pr)
        except ScmError as exc:
            ledger.append(
                state=STATE,
                kind="fallback",
                agent="reporter",
                tool=f"{self.scm.kind}.pull_files",
                detail={"pr": pr, "reason": str(exc)[:300], "code": exc.code},
            )
            why = f"could not list the files of #{pr} to confirm its workflows are unchanged"
            # Too many files to list is the pull request's doing, not the platform's.
            return "workflow_untrusted" if exc.code == "incomplete" else "platform_unavailable", why
        names = {n for f in files for n in (f.path, f.previous_path) if n}
        hits = sorted(n for n in names if n.startswith(TRUSTED_ONLY))
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool=f"{self.scm.kind}.pull_files",
            detail={"pr": pr, "files": len(files), "trusted_paths_changed": len(hits)},
        )
        if pull.changed_files is not None and len(files) < pull.changed_files:
            why = f"#{pr} changes {pull.changed_files} files and only {len(files)} are listed"
            return "workflow_untrusted", why
        self._files[pr] = files
        if hits:
            return "workflow_untrusted", f"#{pr} changes " + ", ".join(hits[:5])
        return None

    def _untrusted(self, ledger: Ledger) -> tuple[Refused, str] | None:
        """Why the check on this commit cannot be trusted, or None (THREAT_MODEL B5).

        A check run belongs to a commit, not a pull request, so every open PR whose head is this
        commit must target the default branch and leave `.github/` unchanged: otherwise another
        PR's run (with another base, or its own workflow files) could write the latest check. Asked
        before the evaluation is read, and without it: it is what such a PR would have forged.
        """
        try:
            listed = self.scm.commit_pulls(self.head_sha)
        except ScmError as exc:
            ledger.append(
                state=STATE,
                kind="fallback",
                agent="reporter",
                tool=f"{self.scm.kind}.commit_pulls",
                detail={"reason": str(exc)[:300], "code": exc.code},
            )
            return "platform_unavailable", "could not list the pull requests on this commit"
        numbers = sorted(p.number for p in listed if p.open and p.head_sha == self.head_sha)
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool=f"{self.scm.kind}.commit_pulls",
            detail={"listed": len(listed), "open_on_commit": len(numbers)},
        )
        for number in numbers:
            pull = self._pull(ledger, number)
            if isinstance(pull, ScmError):
                return "platform_unavailable", f"could not read #{number}"
            if pull.head_sha != self.head_sha:  # pushed to a moment ago
                continue
            if problem := self._pull_problem(ledger, pull):
                return problem
            self._here[number] = pull
        return None

    def _pull_problem(self, ledger: Ledger, pull: PullRequest) -> tuple[Refused, str] | None:
        if pull.base_ref != self.base_branch:
            why = f"#{pull.number} targets {pull.base_ref[:100]!r}, not the default branch"
            return "workflow_untrusted", why
        return self._files_problem(ledger, pull)

    def _confirm(self, ledger: Ledger, pr: int) -> tuple[Refused, str] | None:
        """Why the pull request that the evaluation names is not one to publish for, or None. The
        number is the artefact's word: with another one it could look like a run that is stale."""
        if pr in self._here:
            return None
        pull = self._pull(ledger, pr)  # closed, or from a fork, which GitHub may not list
        if isinstance(pull, ScmError):
            if pull.status == 404:
                return "evaluation_unusable", f"there is no pull request #{pr}"
            return "platform_unavailable", f"could not read #{pr}"
        if pull.head_sha == self.head_sha:
            return self._pull_problem(ledger, pull)
        if self._here:
            return "evaluation_unusable", f"it is for #{pr}, which is not at this commit"
        return "head_moved", "a newer push has its own run"

    def _distrust(
        self,
        ledger: Ledger,
        run_dir: Path,
        found: tuple[Refused, str],
        factors: Factors,
        pr: int = 0,
    ) -> PublishRun:
        code, why = found
        ledger.append(
            state="REFUSED",
            kind="error",
            agent="reporter",
            detail={"untrusted_workflow": True, "problem": why[:300], "code": code},
        )
        shown = {
            "platform_unavailable": lambda: reporter.check_unconfirmed(why),
            "evaluation_unusable": reporter.check_unusable,
        }.get(code, lambda: reporter.check_untrusted_workflow(why))()
        return self._refuse(ledger, run_dir, code, why, shown, factors, pr)

    def _run(self, tmp: Path, opened: ExitStack) -> PublishRun:
        started = self.clock()
        run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-publish-{self.head_sha[:12]}"
        run_dir = self.s.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(run_dir / "ledger.sqlite", run_id, self.clock)
        opened.callback(ledger.close)
        try:
            s, policy, sources = trusted_settings(
                self.s, self.config_repo, self.config_ref, tmp, ledger, STATE
            )
        except ConfigError as exc:  # no default stands in for a broken file
            ledger.append(
                state="REFUSED",
                kind="error",
                agent="reporter",
                payload={"problem": str(exc)},
                detail={"configuration_refused": True},
            )
            shown = reporter.check_configuration(str(exc))
            return self._refuse(ledger, run_dir, "configuration_refused", str(exc), shown)
        ledger.append(
            state=STATE,
            kind="transition",
            detail={
                "repo": self.repo,
                "head_sha": self.head_sha,
                "pr": self.pr,
                "ci": s.ci,
                "policy_source": sources["policy"],
                "suppressions_source": sources["suppressions"],
            },
        )
        factors = Factors.load(s.factors_dir / FACTORS_FILE)
        if found := self._untrusted(ledger):
            return self._distrust(ledger, run_dir, found, factors)
        try:
            path = find_evaluation(self.artefact)
            ev, digest, size = load_evaluation(path)
            self._bind(ev)
        except InvalidEvaluation as exc:
            ledger.append(
                state="REFUSED",
                kind="error",
                agent="reporter",
                payload={"problem": str(exc)},
                detail={"invalid_evaluation": True, "problem": str(exc)[:300]},
            )
            shown = reporter.check_unusable()
            return self._refuse(ledger, run_dir, "evaluation_unusable", str(exc), shown, factors)
        read = ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool="artefact.read_evaluation",
            detail={
                "sha256": digest,
                "bytes": size,
                "evaluation_run_id": ev.result.ledger_run_id,
                "pr": ev.result.pr_number,
            },
        )
        pr = ev.result.pr_number
        if problem := evidence.keep_evaluation(run_dir, path):
            ledger.append(
                state=STATE,
                kind="fallback",
                agent="reporter",
                tool="artefact.keep",
                detail={"kept": "evaluation only", "problem": problem},
            )
        evidence.write(
            run_dir / evidence.INPUTS,
            RunInputs(
                policy=policy.raw,
                suppressions=s.suppressions(),
                policy_source=sources["policy"],
                suppressions_source=sources["suppressions"],
                factors_version=factors.version,
                factors_sha256=factors.sha256,
                methodology_version=METHODOLOGY_VERSION,
                data_origin=s.data_origin,
            ),
        )
        found = self._confirm(ledger, pr)
        if found and found[0] == "head_moved":
            # Publish nothing, so a required check stays pending.
            record_usage(ledger, self.scm, STATE)
            ledger.append(
                state="STALE",
                kind="transition",
                detail={"pr": pr, "published": False, "code": "head_moved"},
            )
            self._seal(ledger, "stale", factors, pr, "head_moved")
            return PublishRun(
                None,
                "none",
                None,
                run_dir,
                0,
                problem="a newer push has its own run",
                code=found[0],
            )
        if found:
            return self._distrust(ledger, run_dir, found, factors, pr)
        gate_cfg = policy.gate
        try:
            judged = replay.judged(ev, gate_cfg)
        except ValueError as exc:
            ledger.append(
                state="REFUSED",
                kind="error",
                agent="reporter",
                detail={"verdict_error": True, "problem": str(exc)[:300]},
            )
            shown = reporter.check_unusable()
            return self._refuse(
                ledger, run_dir, "evaluation_unusable", str(exc), shown, factors, pr
            )
        reason = judged.reason
        notes = replay.notes(ev, reporter.assumptions_differ(ev.result, gate_cfg))
        # This job's own setting, never the artefact's.
        origin = {"data_origin": s.data_origin}
        judged = dataclasses.replace(judged, result=judged.result.model_copy(update=origin))
        result = judged.result
        net = result.net_kg_co2e_yr
        if result.status == "ack_required":
            need = approval.needs(list(result.projections), gate_cfg, judged.dirs)
            given = accept(ledger, self.scm, pr, gate_cfg, need, self.head_sha, net, STATE)
            result = accepted(judged, given.by, given.reason, given.how, given.not_enough)
        status = result.status
        comment = None
        if ev.comment:
            comment = reporter.gate_comment(
                result,
                gate_cfg,
                factors,
                int(policy.thresholds["lookback_days"]),
                ev.runtime_s,
                ev.energy_wh,
                ev.energy_label,
                reason,
                notes,
                publish_run_id=run_id,
            )
            (run_dir / "comment.md").write_text(comment, encoding="utf-8", newline="\n")
        (run_dir / "gate_result.json").write_text(
            result.model_dump_json(indent=1), encoding="utf-8"
        )
        url = None
        if comment and self.report != "check-run":
            url = upsert(ledger, self.scm, pr, comment, status.upper())
            if url is None and self.report == "comment":  # then nothing else says it
                self._unwritten = "comment_not_written"
        outcome = conclusion(status, gate_cfg)
        title, summary = reporter.check_output(
            result,
            gate_cfg,
            reason,
            factors.source,
            run_id,
            read.seq,
            self.report != "check-run",
            notes,
        )
        added = {f.path: locate.added_lines(f.patch) for f in self._files.get(pr, [])}
        annotations = reporter.annotations(
            result, ev.sources, added, outcome, gate_cfg, factors, run_id
        )
        check_url = self._check(ledger, outcome, title, summary, status.upper(), annotations)
        record_usage(ledger, self.scm, status.upper())
        ledger.append(
            state=status.upper(),
            kind="transition",
            detail={
                "status": status,
                "conclusion": outcome,
                "net_kg_co2e_yr": net,
                "low": result.net_kg_co2e_yr_low,
                "high": result.net_kg_co2e_yr_high,
            },
        )
        self._seal(ledger, status, factors, pr, result.reason_code)
        exit_code = self._exit(1 if outcome == "failure" else 0)
        code = self._unwritten or result.reason_code
        return PublishRun(status, outcome, comment, run_dir, exit_code, url, check_url, code=code)
