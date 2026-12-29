"""`emissiongate metrics`: the queries for a plan's resources, and the files that the sweep and the
gate read, from the answers (ADR-0069). Files only: the customer asks, with a role of theirs."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from emissiongate.agents import telemetry as agent
from emissiongate.contracts import MetricsIndex
from emissiongate.core import planjson, telemetry
from emissiongate.core.factors import Factors
from emissiongate.core.telemetry import Hourly, TelemetryError
from emissiongate.tools import metrics

INDEX, REQUESTS, ANSWERS = "index.json", "requests", "answers"


@dataclass
class Done:
    files: list[str] = field(default_factory=list)
    left: list[tuple[str, str]] = field(default_factory=list)  # (address, why)


def _write(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8", newline="\n")


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise TelemetryError(f"{path.name}: {str(exc)[:200]}") from exc


def queries(
    plan: Path, out: Path, project: str, days: int, now: datetime, factors: Factors
) -> Done:
    """Write `requests/<region>-<n>.json`, each for one GetMetricData request, and `index.json`."""
    with plan.open("rb") as f:
        doc = planjson.load(f.read(planjson.MAX_BYTES + 1))
    if out.exists() and any(out.iterdir()):
        raise TelemetryError(f"{out} is not empty")  # answers to other queries may be in it
    wanted, left = agent.wanted(planjson.changes(doc).before, factors)
    requests, index = telemetry.queries(wanted, project, now, days)
    (out / REQUESTS).mkdir(parents=True, exist_ok=True)
    (out / ANSWERS).mkdir()
    for name, request in requests.items():
        _write(out / REQUESTS / f"{name}.json", request)
    _write(out / INDEX, index.model_dump(mode="json"))
    return Done([f"{x}.json" for x in requests], left)


def _cloudwatch(folder: Path) -> dict[tuple[str, str], Hourly]:
    try:
        index = MetricsIndex.model_validate(_read(folder / INDEX))
    except ValidationError as exc:
        raise TelemetryError(f"{INDEX}: {exc.errors()[0]['msg'][:200]}") from exc
    asked = sorted(p.name for p in (folder / REQUESTS).glob("*.json"))
    if missing := [n for n in asked if not (folder / ANSWERS / n).is_file()]:
        raise TelemetryError(f"there is no answer to {missing[0]}")
    return telemetry.cloudwatch(index, (_read(folder / ANSWERS / n) for n in asked))


def _merged(sources: Iterable[dict[tuple[str, str], Hourly]]) -> dict[tuple[str, str], Hourly]:
    out: dict[tuple[str, str], Hourly] = {}
    for source in sources:
        for key, hourly in source.items():
            out.setdefault(key, Hourly()).add(hourly, key[1])
    return out


def take(folder: Path | None, prometheus: Sequence[Path], data_dir: Path, synthetic: bool) -> Done:
    """Write `metrics/<address>.json` for every resource whose load is known."""
    try:
        sources = [_cloudwatch(folder)] if folder else []
        sources.append(telemetry.prometheus(_read(p) for p in prometheus))
    except (AttributeError, TypeError, KeyError) as exc:  # a shape that neither of them writes
        raise TelemetryError(f"an answer has another form ({type(exc).__name__})") from exc
    done, docs = Done(), {}
    for (project, address), hourly in sorted(_merged(sources).items()):
        name = telemetry.file_name(address, project)
        doc = telemetry.document(hourly, address, project, synthetic)
        if name is None:
            done.left.append((address, "its address is too long for the name of a file"))
        elif isinstance(doc, str):
            done.left.append((address, doc))
        else:
            docs[name] = metrics.checked(doc, f"{name}.json")
    target = data_dir / "metrics"
    target.mkdir(parents=True, exist_ok=True)
    for name, doc in docs.items():  # nothing is written if one of them does not fit
        _write(target / f"{name}.json", doc)
        done.files.append(f"{name}.json")
    return done
