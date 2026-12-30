"""The evidence of a run: written last, checked, replayed, and copied out (ADR-0052, ADR-0053).

`seal` closes a run: it lists every file the run leaves, with its hash, and the end of the ledger's
chain. `check` finds whatever differs from that. `replay` makes the result again from the recorded
facts. Everything that is read here may come from someone else, so it is data: files are hashed and
parsed, never run, and no path in them leaves the directory.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from emissiongate import __version__
from emissiongate.agents import reporter
from emissiongate.config import Settings
from emissiongate.contracts import (
    Engine,
    Evidence,
    EvidenceFile,
    EvidenceInput,
    GateEvaluation,
    GatePrediction,
    GateResult,
    NotEvaluated,
    Refused,
    RunInputs,
)
from emissiongate.core import ledger as ledgers
from emissiongate.core import replay
from emissiongate.core.factors import FactorNotFound, Factors
from emissiongate.core.ledger import Ledger, LedgerReadError
from emissiongate.core.methodology import GATE_VERSIONS, METHODOLOGY_VERSION, NO_US_GRID
from emissiongate.core.policy import Policy, PolicyError

EVIDENCE, INPUTS, LEDGER = "evidence.json", "inputs.json", "ledger.sqlite"
RESULT, EVALUATION, COMMENT = "gate_result.json", "evaluation.json", "comment.md"
KEPT = "evaluation"  # in a publish run: a copy of the evaluate run it is about
# What an evaluate run leaves, and nothing else: whatever is beside it is never copied.
OF_EVALUATE = (EVIDENCE, INPUTS, RESULT, EVALUATION, COMMENT, LEDGER, "prediction.json")
_BLOB = re.compile(r"[0-9a-f]{64}\.json")
MAX_FILES, MAX_BYTES = 5000, 64 * 1024 * 1024
MAX_JSON = 32 * 1024 * 1024
_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}"
PATH = re.compile(rf"{_NAME}(/{_NAME}){{0,3}}")
Kind = Literal["evaluate", "publish", "sweep", "delivery", "feedback", "calibrate", "reconcile"]


WINDOWS_MAX_PATH = 260  # without LongPathsEnabled in the registry


class EvidenceError(ValueError):
    """There is no evidence here that can be read."""


@dataclass(frozen=True)
class About:
    status: str
    repo: str = ""
    pr: int = 0
    head_sha: str = ""
    code: NotEvaluated | Refused | None = None


def write(path: Path, model: BaseModel) -> None:
    path.write_text(model.model_dump_json(indent=1) + "\n", encoding="utf-8", newline="\n")


def files(folder: Path, names: tuple[str, ...] | None = None) -> list[EvidenceFile]:
    """Everything in a run's directory, but the evidence itself."""
    tops = sorted(folder.iterdir()) if names is None else [folder / n for n in names]
    found = [f for top in tops for f in (sorted(top.rglob("*")) if top.is_dir() else [top])]
    return [
        EvidenceFile(path=name, sha256=sha256(f), bytes=f.stat().st_size)
        for f in found
        if f.is_file() and (name := f.relative_to(folder).as_posix()) != EVIDENCE
    ]


def sha256(path: Path) -> str:
    whole = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            whole.update(chunk)
    return whole.hexdigest()


def seal(
    ledger: Ledger,
    kind: Kind,
    settings: Settings,
    now: datetime,
    about: About,
    factors: Factors | None = None,
    names: tuple[str, ...] | None = None,
) -> Path:
    """Close the ledger and write the evidence of its run. `names`: what of the directory is the
    run's, where the user chose the directory and it may hold other files."""
    read = [
        EvidenceInput(
            read_by=str(e.tool),
            name=" ".join(
                str(e.detail[k]) for k in ("project", "side", "resource_id") if e.detail.get(k)
            ),
            sha256=str(e.detail["sha256"]),
        )
        for e in ledger.events()
        if e.tool and e.detail.get("sha256")
    ]
    head, events = ledger.head, len(ledger.events())
    ledger.close()
    folder = ledger.path.parent
    found = Evidence(
        kind=kind,
        run_id=ledger.run_id,
        created_at=now,
        status=about.status,
        reason_code=about.code,
        repo=about.repo,
        pr_number=about.pr,
        head_sha=about.head_sha,
        engine=Engine(
            version=__version__,
            image=settings.image,
            methodology_version=METHODOLOGY_VERSION,
            factors_version=factors.version if factors else None,
            factors_sha256=factors.sha256 if factors else None,
        ),
        inputs=read,
        ledger_events=events,
        ledger_head=head,
        files=files(folder, names),
    )
    write(folder / EVIDENCE, found)
    return folder / EVIDENCE


def keep_evaluation(run_dir: Path, evaluation: Path) -> str | None:
    """Copy the evaluate run beside the publish run that is about it, so one directory has the whole
    record. It comes from the pull request's side of the gate, so only the files that an evaluate
    run writes are taken, by name, and all of them only if they fit each other. Otherwise just the
    evaluation is kept, which is what publish decided on. Returns why, for the ledger."""
    source, kept = evaluation.parent, run_dir / KEPT
    kept.mkdir(parents=True)
    (kept / EVALUATION).write_bytes(evaluation.read_bytes())
    blobs = source / "blobs"
    try:
        found = [source / n for n in OF_EVALUATE if n != EVALUATION]
        found = [f for f in found if f.is_file() and not f.is_symlink()]
        if blobs.is_dir() and not _is_link(blobs):
            some = [f for f in sorted(blobs.iterdir()) if _BLOB.fullmatch(f.name)]
            found += [f for f in some if f.is_file() and not f.is_symlink()]
        if len(found) > MAX_FILES or sum(f.stat().st_size for f in found) > MAX_BYTES:
            raise EvidenceError("its record is too large")
        for f in found:
            target = kept / f.relative_to(source)
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(f.read_bytes())
        checked = check(kept)
        if checked.problems:
            wrong = "; ".join(checked.problems[:3])
            raise EvidenceError(f"its record is not as it was written: {wrong}")
        of = checked.evidence
        if of.kind != "evaluate" or of.pseudonymised_from is not None:
            raise EvidenceError("its record is not that of an evaluate run")
        events(kept)
        schemas = {INPUTS: RunInputs, RESULT: GateResult, "prediction.json": GatePrediction}
        for name, schema in schemas.items():
            if name != "prediction.json" or (kept / name).exists():
                model(kept / name, schema)
    except (EvidenceError, OSError, RecursionError) as exc:
        # All of it was made here a moment ago.
        shutil.rmtree(kept)
        kept.mkdir()
        (kept / EVALUATION).write_bytes(evaluation.read_bytes())
        return str(exc)[:300]
    return None


# ---- reading it again --------------------------------------------------------------------------


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _tree(folder: Path) -> tuple[set[str], set[str]]:
    """(the files below a directory, the links there). No link is followed."""
    found, links = set(), set()
    for here, dirs, names in os.walk(folder):
        for name in (*dirs, *names):
            path = Path(here) / name
            if _is_link(path):
                links.add(path.relative_to(folder).as_posix())
            elif name in names:
                found.add(path.relative_to(folder).as_posix())
        dirs[:] = [d for d in dirs if not _is_link(Path(here) / d)]
    return found, links


def _json(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise EvidenceError(f"there is no {path.name} in {path.parent}")
    if path.stat().st_size > MAX_JSON:
        raise EvidenceError(f"{path.name} is too large")
    return path.read_bytes()


def model[M: BaseModel](path: Path, model: type[M]) -> M:
    try:
        return model.model_validate_json(_json(path))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x)[:60] for x in first["loc"])
        raise EvidenceError(
            f"{path.name} cannot be read by this version: {where}: {first['msg'][:200]}"
        ) from None


def read(folder: Path) -> Evidence:
    return model(folder / EVIDENCE, Evidence)


@dataclass(frozen=True)
class Checked:
    evidence: Evidence
    sha256: str  # of evidence.json: what a signature is of
    problems: tuple[str, ...]
    inner: Checked | None = None  # of the evaluate run that a publish run has beside it


def _unreadable(here: Path, name: str, exc: OSError, windows: bool = os.name == "nt") -> str:
    why = f"{name} cannot be read ({exc.strerror or type(exc).__name__})"
    if windows and len(str(here.absolute())) >= WINDOWS_MAX_PATH:
        why += (
            f". Its full path is longer than Windows allows ({WINDOWS_MAX_PATH} characters): "
            "copy the run to a folder with a shorter path"
        )
    return why


def _same(here: Path, listed: EvidenceFile) -> bool:
    try:
        return here.stat().st_size == listed.bytes and sha256(here) == listed.sha256
    except OSError as exc:  # it is there, but cannot be opened: that says nothing about an edit
        raise EvidenceError(_unreadable(here, listed.path, exc)) from None


def check(folder: Path) -> Checked:
    """Whether a run is as it was when it ended. What this cannot say is who wrote it: for that,
    evidence.json is signed (docs/EVIDENCE.md)."""
    found = read(folder)
    problems = []
    listed = {f.path: f for f in found.files}
    there, links = _tree(folder)
    for path, f in listed.items():
        here = folder / path
        if not PATH.fullmatch(path):
            problems.append(f"{path[:120]!r} is not a name this program writes")
        elif any(path == x or path.startswith(f"{x}/") for x in links):
            problems.append(f"{path} is a link, or behind one")
        elif path not in there:
            problems.append(f"{path} is missing")
        elif not _same(here, f):
            problems.append(f"{path} was changed")
    if LEDGER not in listed:
        problems.append("it lists no ledger")
    if found.kind in ("evaluate", "publish"):  # the directory is the run's alone
        more = (there | links) - set(listed) - {EVIDENCE}
        problems += [f"{x[:120]!r} was added" for x in sorted(more)]
    try:
        chain = ledgers.verify(folder / LEDGER, found.ledger_head)
        problems += [f"the ledger: {x}" for x in chain.problems]
        if not chain.problems and (chain.events, chain.run_id) != (
            found.ledger_events,
            found.run_id,
        ):
            problems.append("the ledger is of another run")
    except LedgerReadError as exc:
        problems.append(f"the ledger: {exc}")
    inner = None
    if f"{KEPT}/{EVIDENCE}" in there:
        inner = check(folder / KEPT)
        problems += [f"the evaluation: {x}" for x in inner.problems]
    return Checked(found, sha256(folder / EVIDENCE), tuple(problems), inner)


@dataclass
class Replayed:
    status: str
    net_kg_co2e_yr: float
    differences: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what was not made again, and why


def replay_run(folder: Path, factors: Factors) -> Replayed:
    """Make a gate run's result again from what the run recorded, and compare."""
    try:
        return _replay(folder, factors)
    except (ValueError, KeyError, TypeError, FactorNotFound) as exc:
        if isinstance(exc, EvidenceError):
            raise
        what = f"{type(exc).__name__}: {str(exc)[:200]}"
        raise EvidenceError(f"what it recorded gives no result ({what})") from exc


def _same_rules(engine: Engine, inputs: RunInputs) -> None:
    """Two records of one run. Which rules it had decides the ranges, so they must not differ."""
    if (engine.methodology_version, engine.factors_sha256) != (
        inputs.methodology_version,
        inputs.factors_sha256,
    ):
        raise EvidenceError("two records of the run name different versions of factors or rules")


def _factors_of(run: RunInputs | Engine, factors: Factors, with_it: str) -> Factors:
    """The factors by the rules of the run's own version, if this version still has them."""
    if run.methodology_version in NO_US_GRID:
        factors = factors.without_us_grid()
    if run.factors_sha256 != factors.sha256 or run.methodology_version not in GATE_VERSIONS:
        raise EvidenceError(
            f"it was made with other factors or rules than this version has; "
            f"replay it with {with_it}"
        )
    return factors


def _replay(folder: Path, factors: Factors) -> Replayed:
    found = read(folder)
    if found.kind == "publish" and not (folder / RESULT).is_file():
        raise EvidenceError(f"this run published no result ({found.status})")
    if found.kind not in ("evaluate", "publish"):
        raise EvidenceError(f"only a run of the gate can be replayed, and this is a {found.kind}")
    inputs, result = model(folder / INPUTS, RunInputs), model(folder / RESULT, GateResult)
    with_it = found.engine.image or f"version {found.engine.version}"
    shipped, factors = factors, _factors_of(inputs, factors, with_it)
    _same_rules(found.engine, inputs)
    try:
        policy = Policy.from_docs(inputs.policy, inputs.suppressions)
    except PolicyError as exc:
        raise EvidenceError(f"its policy cannot be read by this version: {exc}") from None
    platform = inputs.platform
    of = folder if found.kind == "evaluate" else folder / KEPT
    copied = found.pseudonymised_from is not None
    if found.without_evaluation:
        raise EvidenceError(found.without_evaluation)
    if not (of / EVALUATION).is_file():
        raise EvidenceError("the evaluation is not beside it")
    ev = model(of / EVALUATION, GateEvaluation)
    out = Replayed(result.status, result.net_kg_co2e_yr)
    told = events(folder)
    published = found.kind == "publish"
    out.differences += replay.publication(inputs, ev, result, told, policy.gate, published, copied)
    if copied and (result.accepted_by or result.not_accepted):
        out.notes.append("the reasons are not in this copy, so they were not judged again")
    if found.kind == "publish":
        used = [e["detail"] for e in told if e["tool"] == "artefact.read_evaluation"]
        if not copied and [d.get("sha256") for d in used] != [sha256(of / EVALUATION)]:
            out.differences.append("the evaluation is not the one that was read")
        if not (of / INPUTS).is_file():
            if out.differences:
                return out
            raise EvidenceError(
                "the evaluate run left no usable record, so its figures cannot be made again"
            )
        inputs = model(of / INPUTS, RunInputs)
        try:
            theirs = Policy.from_docs(inputs.policy, inputs.suppressions).gate
        except PolicyError as exc:
            raise EvidenceError(f"the evaluation's policy cannot be read: {exc}") from None
        # An evaluation can be published by the next version, so it has rules of its own.
        its = _factors_of(inputs, shipped, with_it)
        _same_rules(read(of).engine, inputs)
        out.differences += replay.evaluation(inputs, ev, its, theirs)
    else:
        out.differences += replay.evaluation(inputs, ev, factors, policy.gate)
    if not (folder / COMMENT).is_file():
        out.notes.append("there is no comment to compare")
        return out
    reason, notes = ev.reason, list(ev.notes)
    if found.kind == "publish":
        reason = replay.judged(ev, policy.gate).reason
        notes = replay.notes(ev, reporter.assumptions_differ(ev.result, policy.gate))
    comment = reporter.gate_comment(
        result,
        policy.gate,
        factors,
        int(policy.thresholds["lookback_days"]),
        ev.runtime_s,
        ev.energy_wh,
        ev.energy_label,
        reason,
        notes,
        publish_run_id=found.run_id if found.kind == "publish" else None,
        platform=platform,
    )
    if comment.encode() != (folder / COMMENT).read_bytes():
        out.differences.append("the comment is not the one these figures give")
    return out


def events(folder: Path) -> list[dict]:
    try:
        return ledgers.rows(folder / LEDGER)
    except LedgerReadError as exc:
        raise EvidenceError(str(exc)) from None
