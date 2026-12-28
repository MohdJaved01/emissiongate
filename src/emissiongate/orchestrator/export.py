"""Finished runs for other systems: JSON Lines, or spans in OpenTelemetry's file format (ADR-0061).
Both are made from the evidence, after the run. Nothing is sent, and nothing listens."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any, get_args

from emissiongate import __version__, logs
from emissiongate.contracts import Evidence, GateEvaluation, GateResult, LedgerEvent, Refused
from emissiongate.orchestrator import evidence

INTERNAL, ERROR = 1, 2  # OpenTelemetry's numbers for a kind of span and for a status
FAILED = frozenset(get_args(Refused)) - {"head_moved"}  # also if there is a result


def metrics(found: Evidence, events: list[dict], folder: Path) -> dict[str, Any]:
    """How the run went, in numbers: how long, how much, and what it asked of others."""
    first, last = (datetime.fromisoformat(events[i]["ts"]) for i in (0, -1))
    plans = [e for e in events if str(e["tool"]).startswith("tofu.") and e["duration_ms"]]
    models = [e for e in events if e["kind"] == "llm_call"]
    usage = next((e["detail"] for e in events if str(e["tool"]).endswith(".usage")), {})
    out: dict[str, Any] = {
        "events": len(events),
        "errors": sum(e["kind"] == "error" for e in events),
        "fallbacks": sum(e["kind"] == "fallback" for e in events),
        "ledger_seconds": (last - first).total_seconds(),
        "tofu_commands": len(plans),
        "tofu_seconds": sum(e["duration_ms"] for e in plans) / 1000,
        "llm_calls": len(models),
        "llm_tokens": sum(
            (e["prompt_tokens"] or 0) + (e["completion_tokens"] or 0) for e in models
        ),
    }
    out |= {f"platform_{k}": v for k, v in usage.items() if isinstance(v, int | float)}
    if (folder / evidence.RESULT).is_file():
        r = evidence.model(folder / evidence.RESULT, GateResult)
        out |= {
            "projects": len(r.projects) or 1,
            "projects_not_evaluated": sum(p.reason is not None for p in r.projects),
            "resources_changed": sum(c.change != "unchanged" for c in r.changes),
            "resources_quantified": sum(p.quantified for p in r.projections),
            "suggestions": len(r.suggestions),
        }
    if found.kind == "evaluate" and (folder / evidence.EVALUATION).is_file():
        ev = evidence.model(folder / evidence.EVALUATION, GateEvaluation)
        out |= {
            "runtime_seconds": ev.runtime_s,
            "energy_wh": ev.energy_wh,
            "energy_label": ev.energy_label,  # measured or estimated (invariant 11)
        }
    return out


NUMBERS = ("seq", "prompt_tokens", "completion_tokens", "duration_ms", "attempt")


def _checked(event: dict) -> dict:
    """An event as this program writes them, or `EvidenceError`: others may have made it."""
    try:
        LedgerEvent.model_validate(
            {k: v for k, v in event.items() if k in LedgerEvent.model_fields}
        )
        at = datetime.fromisoformat(event["ts"])
        sound = at.tzinfo is not None and 2000 <= at.year < 2200
        sound &= all(event[k] is None or 0 <= event[k] < 1 << 40 for k in NUMBERS)
        sound &= all(type(event[k]) in (int, type(None)) for k in NUMBERS)
    except (ValueError, TypeError, KeyError) as exc:
        raise evidence.EvidenceError("its ledger has an event that is none of ours") from exc
    if not sound:
        raise evidence.EvidenceError("its ledger has an event with an impossible number or time")
    return event


def _run(folder: Path) -> tuple[Evidence, dict[str, Any], list[dict]]:
    found = evidence.read(folder)
    events = [_checked(e) for e in evidence.events(folder)]
    if not events:
        raise evidence.EvidenceError("its ledger has no events")
    run = {
        "type": "emissiongate.run",
        "evidence_sha256": evidence.sha256(folder / evidence.EVIDENCE),
        **found.model_dump(mode="json", exclude={"files", "inputs"}),
    }
    try:
        run["metrics"] = metrics(found, events, folder)
    except (ValueError, TypeError, KeyError) as exc:
        raise evidence.EvidenceError("its ledger has values that are no numbers") from exc
    return found, run, events


def lines(folder: Path) -> Iterator[str]:
    """One JSON object per line, for a log system: the run first, then every event of its ledger."""
    found, run, events = _run(folder)
    if (folder / evidence.RESULT).is_file():
        r = evidence.model(folder / evidence.RESULT, GateResult)
        run |= {
            "net_kg_co2e_yr": r.net_kg_co2e_yr,
            "accepted_by": r.accepted_by,
            "accepted_how": r.accepted_how,
            "accepted_reason": r.accepted_reason,
        }
    yield json.dumps(run, sort_keys=True)
    for event in events:
        yield json.dumps(
            {
                "type": "emissiongate.event",
                "repo": found.repo,
                "pr_number": found.pr_number,
                **event,
            },
            sort_keys=True,
        )


def _value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}  # 64 bits, which JSON has no number for
    return {"doubleValue": value} if isinstance(value, float) else {"stringValue": str(value)}


def _attributes(said: dict[str, Any]) -> list[dict[str, Any]]:
    named = {k: v for k, v in sorted(said.items()) if v is not None}
    return [{"key": f"emissiongate.{k}", "value": _value(v)} for k, v in named.items()]


def otlp(folder: Path) -> Iterator[str]:
    """One line for the run: a span for all of it, one for each step that took time, and the rest as
    events. It has the fields that a log may have, and no names (`logs.shown`)."""
    found, run, events = _run(folder)
    trace = hashlib.sha256(f"{found.run_id}\n{found.ledger_head}".encode()).hexdigest()

    def span_id(what: object) -> str:
        return hashlib.sha256(f"{trace}\n{what}".encode()).hexdigest()[:16]

    def nano(ts: str) -> int:
        return round(datetime.fromisoformat(ts).timestamp() * 1000) * 1_000_000

    root, spans, points = span_id("run"), [], []
    start = min(nano(e["ts"]) - (e["duration_ms"] or 0) * 1_000_000 for e in events)
    for e in events:
        at, said = nano(e["ts"]), _attributes(logs.shown(e))
        name = str(e["tool"] or e["kind"])[:100]
        if not e["duration_ms"]:
            points.append({"timeUnixNano": str(at), "name": name, "attributes": said})
            continue
        spans.append(
            {
                "traceId": trace[:32],
                "spanId": span_id(e["seq"]),
                "parentSpanId": root,
                "name": name,
                "kind": INTERNAL,
                "startTimeUnixNano": str(at - e["duration_ms"] * 1_000_000),
                "endTimeUnixNano": str(at),
                "attributes": said,
            }
        )
    keys = ("kind", "status", "reason_code", "evidence_sha256")
    whole = {
        "traceId": trace[:32],
        "spanId": root,
        "name": f"emissiongate {found.kind}",
        "kind": INTERNAL,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(max(nano(e["ts"]) for e in events)),
        "attributes": _attributes(
            {k: run[k] for k in keys} | {f"metrics.{k}": v for k, v in run["metrics"].items()}
        ),
        "events": points,
        "status": {"code": ERROR}
        if found.reason_code in FAILED or found.status == "refused"
        else {},
    }
    service = {"service.name": "emissiongate", "service.version": found.engine.version}
    resource = [{"key": k, "value": _value(v)} for k, v in service.items()]
    scope = {"name": "emissiongate.export", "version": __version__}
    doc = {
        "resourceSpans": [
            {
                "resource": {"attributes": resource},
                "scopeSpans": [{"scope": scope, "spans": [whole, *spans]}],
            }
        ]
    }
    yield json.dumps(doc, sort_keys=True)
