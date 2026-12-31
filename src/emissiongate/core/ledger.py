"""Append-only SQLite ledger (AGENTS.md invariant 8).

INSERT only: triggers reject UPDATE and DELETE. A failed write raises `LedgerWriteError`, which
fails the run. Large payloads are stored by SHA-256 in a blob directory;
`detail` holds scalars only.

Each row also holds the hash of the row before it, so an edit anywhere breaks the chain (`verify`,
ADR-0052). What a chain cannot show is that its end was cut off or that all of it was written again:
for that, the hash of the last row is in the run's evidence, which can be signed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from emissiongate.contracts import EventKind, LedgerEvent

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    state TEXT NOT NULL,
    agent TEXT,
    kind TEXT NOT NULL,
    tool TEXT,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    duration_ms INTEGER,
    attempt INTEGER,
    payload_sha256 TEXT,
    detail TEXT NOT NULL,
    previous TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
"""

COLUMNS = (
    "seq, run_id, ts, state, agent, kind, tool, model, prompt_tokens, completion_tokens,"
    " duration_ms, attempt, payload_sha256, detail"
)
# Of a file that someone else may have made.
MAX_VALUE = 4 * 1024 * 1024
MAX_READ = 128 * 1024 * 1024
Scalar = str | int | float | bool | None
log = logging.getLogger(__name__)


class LedgerWriteError(RuntimeError):
    """The ledger could not record an event. The run must stop."""


class LedgerReadError(RuntimeError):
    """The file is not a ledger that can be verified."""


def _first(run_id: str) -> str:
    """What the first row holds in place of an earlier hash."""
    return sha256_text(f"emissiongate ledger 1\n{run_id}")


def _hash(previous: str, row: tuple) -> str:
    """`row`: the values of `COLUMNS` as they are stored."""
    return sha256_text(json.dumps([previous, *row], separators=(",", ":")))


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Ledger:
    def __init__(
        self,
        path: Path,
        run_id: str,
        clock: Callable[[], datetime],
        blob_dir: Path | None = None,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self._clock = clock
        self.blob_dir = blob_dir if blob_dir is not None else path.parent / "blobs"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(path, isolation_level=None)
            try:
                self._conn.executescript(SCHEMA)
                last = self._conn.execute(
                    "SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1"
                ).fetchone()
                self._seq, self.head = last or (0, _first(run_id))
            except BaseException:  # nobody has it yet who could close it
                self._conn.close()
                raise
        except (sqlite3.Error, OSError) as exc:
            raise LedgerWriteError(f"cannot open ledger at {path}: {exc}") from exc

    def close(self) -> None:
        """Every event is already on disk. Closing again does nothing."""
        self._conn.close()

    def _store_blob(self, payload: Any) -> str:
        text = canonical_json(payload)
        digest = sha256_text(text)
        try:
            self.blob_dir.mkdir(parents=True, exist_ok=True)
            blob = self.blob_dir / f"{digest}.json"
            if not blob.exists():
                blob.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise LedgerWriteError(f"cannot store ledger blob: {exc}") from exc
        return digest

    def append(
        self,
        *,
        state: str,
        kind: EventKind,
        agent: str | None = None,
        tool: str | None = None,
        model: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        duration_ms: int | None = None,
        attempt: int | None = None,
        payload: Any = None,
        detail: dict[str, Scalar] | None = None,
    ) -> LedgerEvent:
        detail = dict(detail or {})
        for key, value in detail.items():
            if not isinstance(value, str | int | float | bool | type(None)):
                raise ValueError(f"ledger detail {key!r} must be a scalar, got {type(value)}")
        payload_sha = self._store_blob(payload) if payload is not None else None
        ts = self._clock()
        seq = self._seq + 1
        row = (
            seq,
            self.run_id,
            ts.isoformat(),
            state,
            agent,
            kind,
            tool,
            model,
            prompt_tokens,
            completion_tokens,
            duration_ms,
            attempt,
            payload_sha,
            canonical_json(detail),
        )
        own = _hash(self.head, row)
        try:  # a second writer would use the same number, and fail
            self._conn.execute(
                f"INSERT INTO events ({COLUMNS}, previous, hash)"  # noqa: S608 our constant
                f" VALUES ({', '.join('?' * (len(row) + 2))})",
                (*row, self.head, own),
            )
        except sqlite3.Error as exc:
            raise LedgerWriteError(f"ledger write failed: {exc}") from exc
        self._seq, self.head = seq, own
        event = LedgerEvent(
            run_id=self.run_id,
            seq=seq,
            ts=ts,
            state=state,
            agent=agent,
            kind=kind,
            tool=tool,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            duration_ms=duration_ms,
            attempt=attempt,
            payload_sha256=payload_sha,
            detail=detail,
        )
        log.info("ledger event", extra={"event": event})  # shown by `logs.py`, by a list of fields
        return event

    def events(self) -> list[LedgerEvent]:
        query = f"SELECT {COLUMNS} FROM events ORDER BY seq"  # noqa: S608 our constant
        rows = self._conn.execute(query).fetchall()
        return [
            LedgerEvent(
                seq=r[0],
                run_id=r[1],
                ts=datetime.fromisoformat(r[2]),
                state=r[3],
                agent=r[4],
                kind=r[5],
                tool=r[6],
                model=r[7],
                prompt_tokens=r[8],
                completion_tokens=r[9],
                duration_ms=r[10],
                attempt=r[11],
                payload_sha256=r[12],
                detail=json.loads(r[13]),
            )
            for r in rows
        ]

    def summary(self) -> dict[str, int]:
        events = self.events()
        kinds = Counter(e.kind for e in events)
        llm = [e for e in events if e.kind == "llm_call"]
        return {
            "events": len(events),
            "tool_calls": kinds.get("tool_call", 0),
            "llm_calls": len(llm),
            "prompt_tokens": sum(e.prompt_tokens or 0 for e in llm),
            "completion_tokens": sum(e.completion_tokens or 0 for e in llm),
            "fallbacks": kinds.get("fallback", 0),
            "transitions": kinds.get("transition", 0),
            "errors": kinds.get("error", 0),
        }


@dataclass(frozen=True)
class Checked:
    run_id: str
    events: int
    head: str  # the hash of the last row
    problems: tuple[str, ...]


def _stored(path: Path) -> list[tuple]:
    """Every row as it is stored, with `previous` and `hash` at the end."""
    if not path.is_file():
        raise LedgerReadError(f"there is no ledger at {path}")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE)
            conn.execute("PRAGMA trusted_schema = OFF")
            kind = conn.execute("SELECT type FROM sqlite_master WHERE name = 'events'").fetchone()
            columns = list(conn.execute("PRAGMA table_xinfo(events)"))
            names = {r[1] for r in columns}
            if any(r[6] for r in columns):  # computed when it is read, to any size
                raise LedgerReadError(f"{path.name} has a column that this program does not write")
            if kind != ("table",) or not {"previous", "hash"} <= names:
                raise LedgerReadError(
                    f"{path.name} has no chain; versions up to 0.5.0 did not write one"
                )
            found, size = [], 0
            query = f"SELECT {COLUMNS}, previous, hash FROM events ORDER BY seq"  # noqa: S608 same
            for row in conn.execute(query):
                size += 200 + sum(len(x) for x in row if isinstance(x, str | bytes))
                if size > MAX_READ:
                    raise LedgerReadError(f"{path.name} is too large")
                found.append(row)
            return found
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise LedgerReadError(f"{path.name} cannot be read as a ledger: {exc}") from exc


def rows(path: Path) -> list[dict]:
    """Every event of a finished ledger, for an export. Nothing is written to the file."""
    names = [*COLUMNS.split(", "), "previous", "hash"]
    found = [dict(zip(names, row, strict=True)) for row in _stored(path)]
    try:
        return [row | {"detail": dict(json.loads(row["detail"]))} for row in found]
    except (TypeError, ValueError) as exc:
        raise LedgerReadError(f"{path.name} has an event that cannot be read") from exc


def verify(path: Path, head: str | None = None) -> Checked:
    """Whether a ledger is as it was written. `head`: the hash its last row must have. The file is
    only read, and what is in it is not trusted. Raises `LedgerReadError` if it is no ledger with a
    chain."""
    rows = _stored(path)
    if not rows:
        return Checked("", 0, "", ("it has no events",))
    run_id, problems = str(rows[0][1]), []
    last = _first(run_id)
    for number, (*row, previous, own) in enumerate(rows, start=1):
        if row[0] != number:
            problems.append(f"event {number} is missing")
            break
        if previous != last or row[1] != run_id:
            problems.append(f"event {number} does not follow from the one before it")
            break
        if any(isinstance(x, bytes) for x in row) or own != _hash(last, tuple(row)):
            problems.append(f"event {number} was changed after it was written")
            break
        last = own
        if row[12] is not None and (wrong := _payload(path.parent / "blobs", str(row[12]))):
            problems.append(f"the payload of event {number} {wrong}")
    if not problems and head is not None and last != head:
        problems.append("it does not end where the evidence says it does")
    return Checked(run_id, len(rows), str(rows[-1][-1]), tuple(problems))


def _payload(folder: Path, digest: str) -> str | None:
    if len(digest) != 64 or not set(digest) <= set("0123456789abcdef"):  # it becomes a path
        return "has a name that is no hash"
    try:
        data = (folder / f"{digest}.json").read_bytes()
    except OSError:
        return "is missing"
    return None if hashlib.sha256(data).hexdigest() == digest else "was changed"
