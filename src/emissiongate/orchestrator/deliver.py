"""Opens the drafts of a finished run of the sweep as pull requests (ADR-0068).

This is the only step that holds a token which can write to a repository. It plans nothing, computes
nothing and asks no model: it opens what the run wrote, if everything below still holds. The
configuration, the suppressions and the code are those of the default branch as it is now.
"""

from __future__ import annotations

import json
import re
import secrets
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, get_args

from pydantic import ValidationError

from emissiongate.agents.validator import unified_diff
from emissiongate.config import Settings
from emissiongate.contracts import (
    CodeRef,
    Delivered,
    Delivery,
    Intervention,
    PullRequestDraft,
    RunManifest,
)
from emissiongate.core import delivery, locate
from emissiongate.core.consumer import ConfigError
from emissiongate.core.delivery import Marker
from emissiongate.core.ledger import Ledger
from emissiongate.core.policy import Policy
from emissiongate.core.policyfile import Sweep
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.configuration import trusted_settings
from emissiongate.orchestrator.evidence import About, EvidenceError
from emissiongate.orchestrator.gate import record_usage
from emissiongate.report import sanitize
from emissiongate.tools import gitrefs
from emissiongate.tools.scm import Fixes, ScmError

STATE = "DELIVERING"
DELIVERY, MANIFEST, INDEX = "delivery.json", "manifest.json", "prs/index.json"
MAX_BODY = 60_000  # GitHub takes 65,536 characters
CLOCKS = timedelta(minutes=5)  # how far two machines' clocks may differ
Approve = Callable[[list[PullRequestDraft]], str]


class Stop(Exception):
    """Nothing is opened. `code` 0 if that is as somebody configured it, else 1."""

    def __init__(self, reason: str, code: Literal[0, 1] = 1) -> None:
        super().__init__(reason)
        self.code = code


@dataclass
class DeliveryRun:
    delivery: Delivery
    run_dir: Path
    exit_code: int


@dataclass(frozen=True)
class Source:
    """What the run of the sweep left, checked."""

    manifest: RunManifest
    code: CodeRef
    drafts: list[PullRequestDraft]
    evidence_sha256: str


@dataclass
class _Outcome:
    """Collected while it runs, so that what was opened is recorded if a later step fails."""

    source: Source | None = None
    base_sha: str = ""
    approved_by: str = ""
    drafts: list[Delivered] = field(default_factory=list)


def approved_in_actions(host: Fixes, run: str, environment: str) -> str:
    """Whoever let this job into its environment, as GitHub says (Gate 1)."""
    if not environment:
        raise Stop("in GitHub Actions, name the environment with its reviewers (--environment)")
    if not re.fullmatch(r"[0-9]{1,20}", run):
        raise Stop("GitHub does not say which run this is")
    who = [a.login for a in host.approvals(run) if environment in a.environments]
    if not who:
        raise Stop(
            f"nobody approved this run: the environment {environment} needs required reviewers"
        )
    return ", ".join(dict.fromkeys(who))


def read_run(folder: Path) -> Source:
    """A run of the sweep, if it is as it was when it ended."""
    checked = evidence.check(folder)
    found = checked.evidence
    if checked.problems:
        raise Stop("the run is not as it was written: " + "; ".join(checked.problems[:3]))
    if found.kind != "sweep" or found.pseudonymised_from is not None:
        raise Stop("this is not a run of the sweep")
    if found.status not in ("DONE", "BUDGET_STOPPED"):
        raise Stop(f"the run did not finish ({found.status})")
    if not {MANIFEST, INDEX} <= {f.path for f in found.files}:
        raise Stop("the run has no drafts that its evidence covers")
    manifest = evidence.model(folder / MANIFEST, RunManifest)
    if manifest.run_id != found.run_id:
        raise Stop("the manifest is of another run")
    if manifest.code is None:
        raise Stop("the run is of the demo, which is in no repository")
    try:
        rows = json.loads((folder / INDEX).read_bytes())
        extra = ("resource_id", "intervention")
        rows = [{k: v for k, v in row.items() if k not in extra} for row in rows]
        drafts = [PullRequestDraft.model_validate(row) for row in rows]
    except (ValidationError, ValueError, TypeError, AttributeError) as exc:
        raise Stop(f"its drafts cannot be read by this version ({type(exc).__name__})") from None
    drafts = [d for d in drafts if d.status == "drafted"]
    return Source(manifest, manifest.code, drafts, checked.sha256)


def _parts(d: PullRequestDraft) -> tuple[str, Intervention]:
    rid, _, kind = d.candidate_id.partition(":")
    for known in get_args(Intervention):
        if kind == known:
            return rid, known
    raise Stop(f"{d.candidate_id[:100]!r} is not a fix of this version")


def _written(d: PullRequestDraft, directory: str) -> dict[str, tuple[bytes, str]]:
    """Path in the repository -> (the new content, git's name of what it replaces)."""
    rid, kind = _parts(d)
    names = sorted(d.files)
    if (
        not names
        or set(names) != set(d.base)
        or any(re.search(r"[/\\]", n) or not n.endswith(locate.NATIVE) for n in names)
        or not d.addresses
        or d.branch != delivery.branch(directory, rid, kind, d.addresses[0])
        or d.kg_co2e_saved_yr is None
        or (d.measured_from is None and kind != "storage_tier")
        or len(d.body_md) > MAX_BODY
    ):
        raise Stop(f"the draft of {rid[:100]} is not one that this version writes")
    top = f"{directory}/" if directory else ""
    return {top + n: (d.files[n].encode("utf-8"), d.base[n]) for n in names}


def allowed(s: Settings, checkout: Path, head: str, tmp: Path, ledger: Ledger) -> Policy:
    """The policy in force on the default branch, if a file of the repository itself says that pull
    requests may be opened."""
    _, policy, sources = trusted_settings(s, checkout, head, tmp, ledger, STATE)
    if f"commit:{head}:" not in sources["policy"]:
        raise Stop(
            "the repository does not allow it: sweep.pull_requests in .emissiongate/config.yml "
            "on its default branch",
            0,
        )
    return policy


class Deliverer:
    def __init__(
        self,
        settings: Settings,
        run: Path,
        repo: str,
        checkout: Path,
        host: Fixes,
        approve: Approve,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        progress: Callable[[str], None] = lambda line: None,
    ) -> None:
        """`checkout`: of the repository, with the default branch as it is now and its history.
        `approve` says who approved exactly these drafts, or raises `Stop`."""
        self.s, self.folder, self.repo, self.checkout = settings, run, repo, checkout
        self.host, self.approve, self.clock, self.progress = host, approve, clock, progress

    def run(self) -> DeliveryRun:
        with ExitStack() as opened:  # the ledger, which `seal` closes, but not after a crash
            return self._recorded(opened)

    def _recorded(self, opened: ExitStack) -> DeliveryRun:
        now = self.clock()
        run_id = f"{now.strftime('%Y%m%dT%H%M%SZ')}-delivery-{secrets.token_hex(3)}"
        run_dir = self.s.runs_dir / run_id
        run_dir.mkdir(parents=True)
        ledger = Ledger(run_dir / "ledger.sqlite", run_id, self.clock)
        opened.callback(ledger.close)
        out, stopped, code = _Outcome(), "", 0
        try:
            with tempfile.TemporaryDirectory(prefix="eg-deliver-") as tmp:
                self._run(ledger, now, Path(tmp), out)
        except Stop as exc:
            stopped, code = str(exc), exc.code
        except (EvidenceError, ConfigError, gitrefs.GitError) as exc:
            stopped, code = str(exc)[:500], 1
        except ScmError as exc:
            stopped, code = f"GitHub: {exc}"[:500], 2
        if any(d.outcome == "failed" for d in out.drafts):
            code = 2
        if stopped:
            detail = {"reason": stopped, "exit_code": code}
            ledger.append(state=STATE, kind="fallback" if code == 0 else "error", detail=detail)
        record_usage(ledger, self.host, STATE)
        found = Delivery(
            run_id=run_id,
            created_at=now,
            sweep_run_id=out.source.manifest.run_id if out.source else "",
            sweep_evidence_sha256=out.source.evidence_sha256 if out.source else "",
            data_origin=out.source.manifest.data_origin if out.source else None,
            repo=self.repo,
            base_sha=out.base_sha,
            approved_by=out.approved_by,
            stopped=stopped,
            drafts=out.drafts,
        )
        evidence.write(run_dir / DELIVERY, found)
        some = any(d.outcome == "opened" for d in out.drafts)
        status = "failed" if code == 2 else "opened" if some else "nothing_opened"
        about = About(status, self.repo, head_sha=out.base_sha)
        evidence.seal(ledger, "delivery", self.s, self.clock(), about)
        return DeliveryRun(found, run_dir, code)

    # ---- before anything is written ------------------------------------------------------------

    def _run(self, ledger: Ledger, now: datetime, tmp: Path, out: _Outcome) -> None:
        source = out.source = read_run(self.folder)
        ledger.append(
            state=STATE,
            kind="tool_call",
            agent="reporter",
            tool="sweep.read_run",
            detail={
                "resource_id": source.manifest.run_id,
                "sha256": source.evidence_sha256,
                "commit": source.code.commit,
                "directory": source.code.directory,
                "drafts": len(source.drafts),
            },
        )
        age = now - source.manifest.started_at
        if age > delivery.MAX_AGE or age < -CLOCKS:
            raise Stop(
                f"the run is of {source.manifest.started_at:%Y-%m-%d}; run the sweep again after "
                f"{delivery.MAX_AGE.days} days"
            )
        into = self.host.default_branch()
        head = self.host.head(into)
        if head is None:
            raise Stop(f"the repository has no commit on {into}")
        out.base_sha = head
        self._same_code(source.code, into, head)
        policy = self._policy(ledger, head, tmp, source)
        rules = Sweep.model_validate(policy.raw.get("sweep") or {})
        if why := delivery.stopped(rules, now):
            raise Stop(why, 0)
        if not source.drafts:
            raise Stop("the run has no drafts", 0)
        since = [d.measured_from for d in source.drafts if d.measured_from is not None]
        ready, before = [], self.host.ours(min([now - delivery.WEEK, *since]))
        for d in source.drafts:
            files = _written(d, source.code.directory)
            why = self._not_again(d, files, policy, now, head)
            if not why and d.measured_from is not None:
                resource = (source.code.directory, _parts(d)[0], d.addresses[0])
                why = delivery.too_soon(resource, before, d.measured_from)
            if why:
                self._note(out, d, "skipped", why)
            else:
                ready.append((d, files))
        room, limit = delivery.room(rules, before, now)
        for d, _ in ready[room:]:
            self._note(out, d, "skipped", limit)
        ready = ready[:room]
        if not ready:
            raise Stop("there is nothing to open", 0)
        out.approved_by = self.approve([d for d, _ in ready])
        ledger.append(
            state=STATE,
            kind="human_gate",
            detail={
                "gate": "Gate 1: open these pull requests",
                "approved_by": out.approved_by,
                "candidates": ",".join(d.candidate_id for d, _ in ready),
            },
        )
        for d, files in ready:
            self._deliver(ledger, out, d, files, into, head)

    def _same_code(self, code: CodeRef, into: str, head: str) -> None:
        try:
            gitrefs.rev_parse(self.checkout, head)
            gitrefs.rev_parse(self.checkout, code.commit)
        except gitrefs.GitError:
            raise Stop(
                f"the checkout lacks the commit of the run, or the last one of {into}: "
                "fetch the default branch with its history"
            ) from None
        if gitrefs.merge_base(self.checkout, code.commit, head) != code.commit:
            raise Stop(f"the run is of a commit that is not on {into}")
        changed = gitrefs.changed(self.checkout, code.commit, head)
        if touched := delivery.touches(code.directory, changed):
            raise Stop(
                f"the code changed after the run ({', '.join(touched[:3])}"
                f"{', …' if len(touched) > 3 else ''}): run the sweep again"
            )

    def _policy(self, ledger: Ledger, head: str, tmp: Path, source: Source) -> Policy:
        policy = allowed(self.s, self.checkout, head, tmp, ledger)
        if delivery.policy_key(policy.raw) != source.manifest.policy_sha256:
            raise Stop("the policy changed after the run: run the sweep again")
        return policy

    def _not_again(
        self,
        d: PullRequestDraft,
        files: dict[str, tuple[bytes, str]],
        policy: Policy,
        now: datetime,
        head: str,
    ) -> str | None:
        """Why this one is not opened, or None."""
        rid, kind = _parts(d)
        if why := policy.suppressed((rid, *d.addresses), kind, now.date()):
            return f"it is suppressed ({why})"
        for path, (new, base) in files.items():
            blob = gitrefs.read_blob(self.checkout, head, path)
            if blob is None or delivery.git_blob(blob) != base:
                return f"{path} is not as the run read it"
            if not self._shown(d, path.rsplit("/", 1)[-1], blob, new):
                return "its text does not show all that it would change"
        if why := delivery.seen_before(d.branch, self.host.pulls_of(d.branch)):
            return why
        if self.host.head(d.branch) is not None:
            there = self.host.difference(head, d.branch)
            ours = {p: delivery.git_blob(new) for p, (new, _) in files.items()}
            if any(ours.get(p) != name for p, name in there.items()):
                return f"the branch {d.branch} is there with something else in it; delete it first"
            rest = {p: base for p, (_, base) in files.items() if p not in there}
            if any(self.host.blob(d.branch, p) != base for p, base in rest.items()):
                return f"the branch {d.branch} is there from an earlier time; delete it first"
        return None

    def _shown(self, d: PullRequestDraft, name: str, old: bytes, new: bytes) -> bool:
        """Whether the text that a person read, in the draft and its file, has this change."""
        rid, _ = _parts(d)
        change = unified_diff(name, old.decode("utf-8", "replace"), new.decode("utf-8"))
        try:
            read = (self.folder / "prs" / f"{rid}.md").read_bytes()
        except OSError:
            return False
        shown = sanitize.fence(change, "diff", limit=len(change)) in d.body_md
        return shown and read == d.body_md.encode("utf-8")

    # ---- the writes ----------------------------------------------------------------------------

    def _note(
        self,
        out: _Outcome,
        d: PullRequestDraft,
        outcome: Literal["opened", "skipped", "failed"],
        reason: str = "",
        number: int | None = None,
        url: str = "",
    ) -> None:
        out.drafts.append(
            Delivered(
                candidate_id=d.candidate_id,
                branch=d.branch,
                outcome=outcome,
                reason=reason,
                number=number,
                url=url,
                kg_co2e_saved_yr=d.kg_co2e_saved_yr,
                ledger_event_id=d.ledger_event_id,
            )
        )
        self.progress(f"{d.candidate_id}: {outcome} {url or reason}")

    def _deliver(
        self,
        ledger: Ledger,
        out: _Outcome,
        d: PullRequestDraft,
        files: dict[str, tuple[bytes, str]],
        into: str,
        head: str,
    ) -> None:
        """One branch, a commit for each file, one pull request. If a step fails, the error ends the
        run: the next one finds the branch and goes on."""

        def wrote(tool: str, **detail: str | int) -> None:
            ledger.append(
                state=STATE,
                kind="tool_call",
                agent="reporter",
                tool=f"{self.host.kind}.{tool}",
                detail={"candidate_id": d.candidate_id, "branch": d.branch} | detail,
            )

        assert out.source is not None
        rid, kind = _parts(d)
        run = out.source.manifest.run_id
        try:
            done: dict[str, str | None] = {}
            if self.host.head(d.branch) is None:
                self.host.create_branch(d.branch, head)
                wrote("create_branch", sha=head)
            else:
                done = self.host.difference(head, d.branch)
            for path, (new, base) in files.items():
                if path in done:
                    continue
                message = f"{d.title}\n\nProposed by EmissionGate, run {run}."
                sha = self.host.commit(d.branch, path, new, base, message)
                wrote("commit", path=path, sha=sha)
            marker = Marker(out.source.code.directory, rid, kind, d.addresses[0])
            body = (
                f"{d.body_md.rstrip()}\n\n---\nOpened by `emissiongate deliver`, approved by "
                f"{sanitize.code(out.approved_by)}. A person merges it or closes it.\n\n"
                f"{delivery.write_marker(marker)}\n"
            )
            number, url = self.host.open(d.branch, into, d.title, body)
            wrote("open", number=number, url=url)
        except ScmError as exc:
            if exc.status == 409:  # somebody was faster; the others can still be opened
                self._note(out, d, "skipped", f"{d.branch} has changed meanwhile")
                detail = {"candidate_id": d.candidate_id, "reason": str(exc)[:300]}
                ledger.append(state=STATE, kind="fallback", tool="commit", detail=detail)
                return
            self._note(out, d, "failed", str(exc)[:300])
            raise
        self._note(out, d, "opened", number=number, url=url)
        labels = ["emissiongate", f"eg/{kind}"]
        if out.source.manifest.data_origin == "synthetic":
            labels.append("synthetic")
        try:
            self.host.label(number, labels)
            wrote("label", number=number)
        except ScmError as exc:  # it is open, and labels only help people
            detail = {"number": number, "reason": str(exc)[:300]}
            ledger.append(state=STATE, kind="fallback", tool="label", detail=detail)
