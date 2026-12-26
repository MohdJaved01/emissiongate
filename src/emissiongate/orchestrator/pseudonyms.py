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
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from emissiongate.contracts import Evidence, EvidenceFile
from emissiongate.core import ledger as ledgers
from emissiongate.core.ledger import Ledger
from emissiongate.orchestrator import evidence
from emissiongate.orchestrator.evidence import EvidenceError

MIN_KEY = 32
REMOVED = "[removed]"
PEOPLE = ("accepted_by", "not_accepted_from", "login")  # in the ledger's details
OWNER = "(owner: {})"  # in the comment's note about a suppression that ended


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
        _none_left(out, names)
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
    if found.inner is not None:
        _copy(folder / evidence.KEPT, out / evidence.KEPT, names, found.inner)
    for f in of.files:
        path = Path(f.path)
        if path.parts[0] in (evidence.KEPT, "blobs", evidence.LEDGER, evidence.COMMENT):
            continue
        doc = json.loads((folder / path).read_text(encoding="utf-8"))
        edit = {
            evidence.INPUTS: _inputs,
            evidence.RESULT: _result,
            evidence.EVALUATION: _evaluation,
        }.get(f.path)
        text = json.dumps(edit(doc, names) if edit else doc, indent=1, ensure_ascii=False)
        (out / path).write_text(text + "\n", encoding="utf-8", newline="\n")
    head = _ledger(folder, out, of.run_id, names)
    listed = evidence.files(out)
    made = of.model_copy(
        update={
            "files": [EvidenceFile.model_validate(x.model_dump()) for x in listed],
            "ledger_head": head,
            "pseudonymised_from": found.sha256,
        }
    )
    evidence.write(out / evidence.EVIDENCE, made)
    return made


def _ledger(folder: Path, out: Path, run_id: str, names: _Names) -> str:
    """The same events with the same times, in a chain of its own."""
    now: list[datetime] = []
    new = Ledger(out / evidence.LEDGER, run_id, lambda: now[-1])
    for row in ledgers.rows(folder / evidence.LEDGER):
        detail: dict[str, Any] = dict(row["detail"])
        for key in PEOPLE:
            if detail.get(key):
                detail[key] = names.of(str(detail[key]))
        if row["kind"] == "human_gate" and "reason" in detail:
            detail["reason"] = REMOVED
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
    new.close()
    return new.head


def _inputs(doc: dict, names: _Names) -> dict:
    gate = doc["policy"].get("gate", {})
    asked = [gate.get("approval"), *(r.get("approval") for r in gate.get("rules") or [])]
    groups = [a.get("approvers") for a in asked if a] + [gate.get("break_glass")]
    for group in groups:
        if group and group.get("users"):
            group["users"] = [names.of(u) for u in group["users"]]
    for entry in doc["suppressions"].get("suppressions") or []:
        entry["owner"], entry["reason"] = names.of(entry["owner"]), REMOVED
    return doc


def _result(doc: dict, names: _Names) -> dict:
    if doc.get("accepted_by"):
        doc["accepted_by"] = names.of(doc["accepted_by"])
    if doc.get("accepted_reason"):
        doc["accepted_reason"] = REMOVED
    return doc


def _evaluation(doc: dict, names: _Names) -> dict:
    notes = []
    for note in doc.get("notes", []):
        head, start, rest = note.partition(OWNER.split("{}")[0])
        if start and rest.endswith(")"):
            note = f"{head}{OWNER.format(names.of(rest[:-1]))}"
        notes.append(note)
    return doc | {"notes": notes}


def _none_left(out: Path, names: _Names) -> None:
    """Looks for every name in every file, as a value, a mention or an owner. A name nobody thought
    of is why this is not left to the edits above."""
    for f in evidence.files(out):
        if f.path.endswith(".sqlite"):
            text = json.dumps(ledgers.rows(out / f.path), ensure_ascii=False)
        else:
            text = (out / f.path).read_text(encoding="utf-8")
        low = text.casefold()
        for name in names.seen:
            quoted = json.dumps(name, ensure_ascii=False)
            if any(x.casefold() in low for x in (quoted, f"@{name}", OWNER.format(name))):
                raise EvidenceError(f"a name is still in {f.path}; nothing was written")
