import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from emissiongate.core.ledger import (
    Checked,
    Ledger,
    LedgerReadError,
    LedgerWriteError,
    verify,
)


def _clock() -> datetime:
    return datetime(2026, 10, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    with closing(Ledger(tmp_path / "ledger.sqlite", "run-test", _clock)) as opened:
        yield opened


def test_append_is_monotonic_and_hashes_payload(ledger: Ledger) -> None:
    a = ledger.append(state="SCOPED", kind="transition")
    b = ledger.append(state="COLLECTING", kind="tool_call", tool="cur.load", payload={"rows": 3})
    assert (a.seq, b.seq) == (1, 2)
    assert b.payload_sha256 and len(b.payload_sha256) == 64
    assert (ledger.blob_dir / f"{b.payload_sha256}.json").exists()
    assert [e.seq for e in ledger.events()] == [1, 2]


def test_llm_call_records_tokens(ledger: Ledger) -> None:
    ledger.append(
        state="DELIVERING",
        kind="llm_call",
        model="gpt-oss:20b@medium",
        prompt_tokens=120,
        completion_tokens=40,
        duration_ms=900,
        attempt=1,
    )
    summary = ledger.summary()
    assert summary["llm_calls"] == 1
    assert summary["prompt_tokens"] == 120


def test_update_and_delete_are_rejected(ledger: Ledger, tmp_path: Path) -> None:
    ledger.append(state="SCOPED", kind="transition")
    conn = sqlite3.connect(tmp_path / "ledger.sqlite")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE events SET state = 'X'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM events")
    conn.close()


def test_failed_write_raises(ledger: Ledger) -> None:
    ledger.close()
    with pytest.raises(LedgerWriteError):
        ledger.append(state="SCOPED", kind="transition")


def test_detail_must_be_scalar(ledger: Ledger) -> None:
    with pytest.raises(ValueError):
        ledger.append(state="SCOPED", kind="transition", detail={"bad": [1, 2]})  # type: ignore[dict-item]


# ---- the chain (ADR-0052) ----


def _filled(tmp_path: Path) -> tuple[Path, str]:
    ledger = Ledger(tmp_path / "run" / "ledger.sqlite", "run-test", _clock)
    ledger.append(state="A", kind="transition", detail={"x": 0.1, "name": "zoë"})
    ledger.append(state="A", kind="tool_call", tool="t", payload={"rows": 3}, duration_ms=5)
    ledger.append(state="B", kind="transition")
    head = ledger.head
    ledger.close()
    return ledger.path, head


def _edit(path: Path, *statements: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("DROP TRIGGER events_no_update")
    conn.execute("DROP TRIGGER events_no_delete")
    for s in statements:
        conn.execute(s)
    conn.commit()
    conn.close()


def test_each_row_holds_the_hash_of_the_one_before(tmp_path: Path) -> None:
    path, head = _filled(tmp_path)
    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
    conn.close()
    before = hashlib.sha256(b"emissiongate ledger 1\nrun-test").hexdigest()
    for row in rows:
        *said, previous, own = row
        assert previous == before
        text = json.dumps([previous, *said], separators=(",", ":"))
        before = hashlib.sha256(text.encode()).hexdigest()
        assert own == before
    assert head == before
    assert verify(path, head) == Checked("run-test", 3, head, ())


def test_a_reopened_ledger_goes_on_with_its_chain(tmp_path: Path) -> None:
    path, _ = _filled(tmp_path)
    again = Ledger(path, "run-test", _clock)
    again.append(state="C", kind="transition")
    again.close()
    found = verify(path)
    assert (found.events, found.head, found.problems) == (4, again.head, ())


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        ("UPDATE events SET state = 'X' WHERE seq = 2", "event 2 "),
        ("UPDATE events SET detail = '{\"x\":0.2}' WHERE seq = 1", "event 1 "),
        ("UPDATE events SET ts = '2026-10-05T12:00:01+00:00' WHERE seq = 3", "event 3 "),
        ("UPDATE events SET hash = previous WHERE seq = 3", "event 3 "),
        ("UPDATE events SET duration_ms = NULL WHERE seq = 2", "event 2 "),
        ("DELETE FROM events WHERE seq = 1", "event 1 is missing"),
        ("DELETE FROM events WHERE seq = 2", "event 2 is missing"),
        ("UPDATE events SET run_id = 'other'", "event 1 "),
        ("DELETE FROM events", "it has no events"),
    ],
)
def test_any_edit_is_found(tmp_path: Path, edit: str, why: str) -> None:
    path, _ = _filled(tmp_path)
    _edit(path, edit)
    assert why in verify(path).problems[0]


def test_what_only_the_recorded_end_can_show(tmp_path: Path) -> None:
    """A chain cannot say that its last events are gone, or that all of it was written again."""
    path, head = _filled(tmp_path)
    _edit(path, "DELETE FROM events WHERE seq = 3")
    assert verify(path).problems == ()
    assert "does not end where the evidence says" in verify(path, head).problems[0]


@pytest.mark.parametrize("gone", [True, False])
def test_a_payload_is_part_of_the_record(tmp_path: Path, gone: bool) -> None:
    path, head = _filled(tmp_path)
    (blob,) = (path.parent / "blobs").iterdir()
    blob.unlink() if gone else blob.write_text('{"rows":4}', encoding="utf-8")
    (problem,) = verify(path, head).problems
    assert problem == f"the payload of event 2 {'is missing' if gone else 'was changed'}"


def test_a_ledger_without_a_chain_or_no_ledger_is_not_verified(tmp_path: Path) -> None:
    """Versions up to 0.5.0 wrote none."""
    old = tmp_path / "old.sqlite"
    conn = sqlite3.connect(old)
    conn.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, run_id TEXT)")
    conn.close()
    with pytest.raises(LedgerReadError, match="has no chain"):
        verify(old)
    view = tmp_path / "view.sqlite"
    conn = sqlite3.connect(view)
    conn.execute("CREATE VIEW events AS SELECT 1 AS seq")
    conn.close()
    with pytest.raises(LedgerReadError):
        verify(view)
    (tmp_path / "text.sqlite").write_text("not a database, but long enough to be read as one" * 9)
    with pytest.raises(LedgerReadError):
        verify(tmp_path / "text.sqlite")
    with pytest.raises(LedgerReadError):
        verify(tmp_path / "none.sqlite")
    assert not (tmp_path / "none.sqlite").exists()
