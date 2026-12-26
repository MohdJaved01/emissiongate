"""A copy of a gate run's evidence without names, to keep for years (ADR-0054).

Storage that nobody can delete from is the wrong place for a login or for what someone wrote. The
copy has a pseudonym for each person, made with a key that the customer keeps: the same person is
the same pseudonym in every run, and without the key nobody can say who. Reasons are removed, and so
is the comment, which is on the pull request anyway.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from emissiongate.contracts import Evidence, EvidenceFile
from emissiongate.core import ledger as ledgers
from emissiongate.core.ledger import Ledger
from emissiongate.core.replay import REMOVED
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.evidence import EvidenceError

MIN_KEY = 32
PEOPLE = ("accepted_by", "not_accepted_from", "login")  # in the ledger's details
OWNER = "(owner: {})"  # in the comment's note about a suppression that ended
USER = re.compile(r"the user `([^`]+)`")  # how `core/approval.py` names one in a sentence
HTTP = re.compile(r": (HTTP [0-9]{3})\b")
# Fields that name something else. A resource, a team or an environment may be called like a person.
NOT_PEOPLE = {"address", "project", "name", "dir", "path", "paths", "teams", "team"}
NOT_PEOPLE |= {"environments", "resource_id", "rule", "role", "label", "repo", "ticket"}
NOT_PEOPLE |= {"base_ref", "region", "values", "image", "policy_source", "suppressions_source"}
NOT_PEOPLE |= {"telemetry", "data_origin"}
NO_EVALUATION = "the evaluation could not be copied without names; the original has it"
BAD = (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError)


class _Names:
    def __init__(self, key: str) -> None:
        if len(key) < MIN_KEY:
            raise EvidenceError(f"the key for pseudonyms must have {MIN_KEY} characters or more")
        self._key = key.encode()
        self.seen: dict[str, str] = {}

    def of(self, name: str) -> str:
        same = name.casefold()  # GitHub does not tell Sam from sam
        digest = hmac.new(self._key, same.encode(), hashlib.sha256).hexdigest()
        self.seen[name] = f"person-{digest[:16]}"
        return self.seen[name]

    def more(self) -> _Names:
        """These names, to which others can be added without touching these."""
        out = _Names(self._key.decode())
        out.seen = dict(self.seen)
        return out

    def text(self, sentence: str) -> str:
        return USER.sub(lambda m: f"the user `{self.of(m[1])}`", sentence)


def pseudonymise(folder: Path, out: Path, key: str) -> Evidence:
    """Write the copy to `out`, which must not exist. The run must be as it was when it ended."""
    names = _Names(key)
    found = evidence.check(folder)
    if found.problems:
        raise EvidenceError("it is not as it was written: " + "; ".join(found.problems[:5]))
    if out.exists():
        raise EvidenceError(f"{out} exists already")
    try:
        made = _copy(folder, out, names, found)
    except BAD as exc:
        shutil.rmtree(out, ignore_errors=True)
        if isinstance(exc, EvidenceError):
            raise
        raise EvidenceError(
            f"it has something that cannot be copied ({type(exc).__name__})"
        ) from exc
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)  # ours: it did not exist before
        raise
    return made


def _copy(folder: Path, out: Path, names: _Names, found: evidence.Checked) -> Evidence:
    of = found.evidence
    if of.kind not in ("evaluate", "publish"):
        raise EvidenceError(f"only a run of the gate can be copied, and this is a {of.kind}")
    if of.pseudonymised_from is not None:
        raise EvidenceError("it is such a copy already")
    out.mkdir(parents=True)
    for f in of.files:
        if Path(f.path).parts[0] in ("blobs", evidence.KEPT, evidence.LEDGER, evidence.COMMENT):
            continue
        _document(folder / f.path, out / f.path, names)
    head = _ledger(folder, out, of.run_id, names)
    _none_left(out, names)
    kept = (folder / evidence.KEPT).is_dir()
    whole = not kept or _kept(folder / evidence.KEPT, out / evidence.KEPT, names, found.inner)
    listed = evidence.files(out)
    made = of.model_copy(
        update={
            "files": [EvidenceFile.model_validate(x.model_dump()) for x in listed],
            "ledger_head": head,
            "pseudonymised_from": found.sha256,
            "without_evaluation": None if whole else NO_EVALUATION,
        }
    )
    evidence.write(out / evidence.EVIDENCE, made)
    return made


def _document(source: Path, target: Path, names: _Names) -> None:
    doc = json.loads(source.read_text(encoding="utf-8"))
    edits = {
        evidence.INPUTS: _inputs,
        evidence.RESULT: _result,
        evidence.EVALUATION: _evaluation,
    }
    if edit := edits.get(source.name):
        doc = edit(doc, names)
    text = json.dumps(doc, indent=1, ensure_ascii=False)
    target.write_text(text + "\n", encoding="utf-8", newline="\n")


def _kept(source: Path, target: Path, names: _Names, found: evidence.Checked | None) -> bool:
    """The evaluate run beside a publish run. It comes from the pull request's side, so whatever is
    in it only ever costs its own copy, never that of the run that published."""
    theirs = names.more()
    try:
        if found is not None:
            _copy(source, target, theirs, found)
        else:
            target.mkdir()
            _document(source / evidence.EVALUATION, target / evidence.EVALUATION, theirs)
            _none_left(target, theirs)
    except BAD:
        shutil.rmtree(target, ignore_errors=True)
        return False
    return True


def _ledger(folder: Path, out: Path, run_id: str, names: _Names) -> str:
    """The same events with the same times, in a chain of its own."""
    now: list[datetime] = []
    new = Ledger(out / evidence.LEDGER, run_id, lambda: now[-1])
    try:
        _events(folder, new, now, names)
    finally:
        new.close()  # also where it fails: an open file cannot be removed on Windows
    return new.head


def _events(folder: Path, new: Ledger, now: list[datetime], names: _Names) -> None:
    for row in ledgers.rows(folder / evidence.LEDGER):
        detail: dict[str, Any] = dict(row["detail"])
        for key in PEOPLE:
            if detail.get(key):
                detail[key] = names.of(str(detail[key]))
        if row["kind"] == "human_gate" and "reason" in detail:
            detail["reason"] = REMOVED
            detail["problems"] = names.text(str(detail.get("problems") or ""))
        if row["kind"] == "fallback" and detail.get("reason"):
            # An error of the platform quotes the address that was asked, with the login in it.
            code = HTTP.search(str(detail["reason"]))
            detail["reason"] = code[1] if code else REMOVED
        payload = None
        if row["payload_sha256"]:
            blob = folder / "blobs" / f"{row['payload_sha256']}.json"
            payload = json.loads(blob.read_text(encoding="utf-8"))
        now.append(datetime.fromisoformat(row["ts"]))
        new.append(
            payload=payload,
            detail=detail,
            **{
                k: row[k]
                for k in (
                    "state",
                    "kind",
                    "agent",
                    "tool",
                    "model",
                    "prompt_tokens",
                    "completion_tokens",
                    "duration_ms",
                    "attempt",
                )
            },
        )


def _inputs(doc: dict, names: _Names) -> dict:
    doc["policy"] = _users(doc["policy"], names)
    for entry in doc["suppressions"].get("suppressions") or []:
        entry["owner"], entry["reason"] = names.of(entry["owner"]), REMOVED
    return doc


def _users(value: Any, names: _Names) -> Any:
    """A policy with its people replaced, wherever it names some."""
    if isinstance(value, list):
        return [_users(x, names) for x in value]
    if not isinstance(value, dict):
        return value
    return {
        k: [names.of(str(x)) for x in v] if k == "users" and v else _users(v, names)
        for k, v in value.items()
    }


def _result(doc: dict, names: _Names) -> dict:
    if doc.get("accepted_by"):
        doc["accepted_by"] = names.of(doc["accepted_by"])
    if doc.get("accepted_reason"):
        doc["accepted_reason"] = REMOVED
    doc["not_accepted"] = [names.text(x) for x in doc.get("not_accepted") or []]
    return doc


def _evaluation(doc: dict, names: _Names) -> dict:
    notes = []
    for note in doc.get("notes", []):
        head, start, rest = note.partition(OWNER.split("{}")[0])
        if start and rest.endswith(")"):
            note = f"{head}{OWNER.format(names.of(rest[:-1]))}"
        notes.append(note)
    return doc | {"notes": notes}


def _strings(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    """Every text of a document that could name a person, with the field it is in."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, str(k))
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v, key)
    elif isinstance(value, str) and key not in NOT_PEOPLE:
        yield key, value


def _none_left(out: Path, names: _Names) -> None:
    """Looks for every name in every file, as a word. A place nobody thought of is why this is not
    left to the edits above."""
    some = "|".join(re.escape(n) for n in sorted(names.seen, key=len, reverse=True))
    if not some:
        return
    word = re.compile(rf"(?<![\w.-])(?:{some})(?![\w-]|\.\w)", re.IGNORECASE)
    for f in evidence.files(out):
        if f.path.endswith(".sqlite"):
            doc: Any = [row["detail"] for row in ledgers.rows(out / f.path)]
        else:
            doc = json.loads((out / f.path).read_text(encoding="utf-8"))
        for key, text in _strings(doc):
            if word.search(text):
                raise EvidenceError(f"a name is still in {f.path}, in {key!r}; nothing was written")
