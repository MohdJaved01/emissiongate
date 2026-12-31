"""No run leaves its ledger open, also not after an error that nobody expected.

A run that ends in the usual ways closes it with its evidence. An open file cannot be moved or
removed on Windows, and a program that calls the engine more than once would collect them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from emissiongate.config import Settings, load_settings
from emissiongate.core.ledger import Ledger, LedgerWriteError
from emissiongate.orchestrator import feedback
from emissiongate.orchestrator.deliver import Deliverer
from emissiongate.orchestrator.gate import Gate, PlanFiles
from emissiongate.orchestrator.job import JobGate
from emissiongate.orchestrator.machine import Machine
from emissiongate.orchestrator.publish import Publisher

SHA = "a" * 40
HOST = SimpleNamespace(kind="github", usage={}, ours=lambda since: [])


def _gate(s: Settings, tmp: Path) -> object:
    return Gate(s, None, SHA, SHA, plans=PlanFiles(plan=tmp / "plan.json")).run()


def _job(s: Settings, tmp: Path) -> object:
    host = SimpleNamespace(kind="gitlab", usage={}, pull=lambda pr: 1 / 0)
    clock = lambda: datetime.now(UTC)  # noqa: E731
    return JobGate(s, host, "o/r", 7, ["main"], tmp, tmp / "plan.json", tmp, clock).run()  # type: ignore[arg-type]


def _publish(s: Settings, tmp: Path) -> object:
    return Publisher(s, tmp, "o/r", SHA, HOST, "main").run()  # type: ignore[arg-type]


def _sweep(s: Settings, tmp: Path) -> object:
    return Machine(s, "offline", 42, "somebody").run()


def _deliver(s: Settings, tmp: Path) -> object:
    return Deliverer(s, tmp / "no-run", "o/r", tmp, HOST, lambda *_: "x").run()  # type: ignore[arg-type]


def _feedback(s: Settings, tmp: Path) -> object:
    return feedback.run(s, "o/r", HOST, 30)  # type: ignore[arg-type]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[Ledger]:
    found: list[Ledger] = []
    init = Ledger.__init__

    def keep(self: Ledger, *args: object, **kw: object) -> None:
        init(self, *args, **kw)  # type: ignore[arg-type]
        found.append(self)

    monkeypatch.setattr(Ledger, "__init__", keep)
    return found


@pytest.mark.parametrize("run", [_gate, _job, _publish, _sweep, _deliver, _feedback])
def test_a_crash_leaves_no_ledger_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opened: list[Ledger],
    run: Callable[[Settings, Path], object],
) -> None:
    def crash(self: Ledger, **_: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(Ledger, "append", crash)
    s = replace(load_settings(tmp_path), runs_dir=tmp_path / "runs")
    with pytest.raises(ZeroDivisionError):
        run(s, tmp_path)
    (ledger,) = opened
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        ledger.events()


def test_a_file_that_is_no_ledger_is_not_left_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[sqlite3.Connection] = []
    connect = sqlite3.connect

    def keep(*args: object, **kw: object) -> sqlite3.Connection:
        made.append(connect(*args, **kw))  # type: ignore[arg-type]
        return made[-1]

    monkeypatch.setattr(sqlite3, "connect", keep)
    path = tmp_path / "ledger.sqlite"
    path.write_bytes(b"this is some other file, and not a database" * 100)
    with pytest.raises(LedgerWriteError):
        Ledger(path, "r", datetime.now)
    (conn,) = made
    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        conn.execute("SELECT 1")
