"""What became of the sweep's pull requests, and what follows from it (ADR-0068). Pure."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import yaml

from emissiongate.contracts import DataOrigin, FeedbackRow
from emissiongate.core import consumer
from emissiongate.core.consumer import ConfigError
from emissiongate.core.delivery import FEEDBACK, Opened, read_marker, rejected
from emissiongate.core.policyfile import Suppression

FOR_DAYS = timedelta(days=180)  # then somebody decides again


@dataclass(frozen=True)
class Figure:
    """What `deliver` recorded for a pull request, and where that is from."""

    kg_co2e_saved_yr: float
    origin: DataOrigin
    run_id: str
    event_id: int | None


def row(o: Opened, figures: dict[int, Figure]) -> FeedbackRow:
    """`figures`: what was proposed, by the records of `deliver`. The text of a pull request has a
    figure too, but anybody can edit that."""
    about, known = read_marker(o.body, o.branch), figures.get(o.number)
    return FeedbackRow(
        number=o.number,
        url=o.url,
        branch=o.branch,
        outcome=o.outcome,
        label=rejected(o),
        directory=about.directory if about else "",
        address=about.address if about else "",
        intervention=about.intervention if about else None,
        created_at=o.created_at,
        closed_at=o.closed_at,
        kg_co2e_saved_yr=known.kg_co2e_saved_yr if known else None,
        data_origin=known.origin if known else None,
        sweep_run_id=known.run_id if known else "",
        ledger_event_id=known.event_id if known else None,
    )


def branch(numbers: Iterable[int]) -> str:
    """The same for the same rejections, so that a proposal somebody closed does not come back."""
    key = hashlib.sha256(",".join(str(n) for n in sorted(numbers)).encode()).hexdigest()[:10]
    return f"{FEEDBACK}{key}"


def suppression(r: FeedbackRow, owner: str, today: date) -> Suppression:
    assert r.label and r.intervention
    return Suppression(
        resource_id=r.address,
        intervention=r.intervention,
        owner=owner[:100] or "unknown",
        reason=f"Pull request #{r.number} was closed without merging it",
        until=today + FOR_DAYS,
        label=r.label,
        source_pr=r.url,
    )


def new_rejections(
    rows: Iterable[FeedbackRow], known: Iterable[Suppression]
) -> tuple[list[FeedbackRow], list[int]]:
    """(rejections without an entry yet, the numbers of those that cannot have one). An entry that
    has expired counts: somebody let it end."""
    seen = {s.source_pr for s in known}
    found, unclear = [], []
    for r in rows:
        if not r.label or r.url in seen:
            continue
        if r.address and r.intervention:
            found.append(r)
        else:
            unclear.append(r.number)
    return found, unclear


# ---- the file ----------------------------------------------------------------------------------


def _items(entries: Sequence[Suppression], indent: int, newline: str) -> str:
    out = []
    for s in entries:
        said = s.model_dump(mode="json", exclude_none=True)
        lines = [f"{k}: {json.dumps(v)}" for k, v in said.items()]
        lines = [("- " if n == 0 else "  ") + line for n, line in enumerate(lines)]
        out += [" " * indent + line for line in lines]
    return "".join(line + newline for line in out)


def _last(node: yaml.Node) -> int:
    """Where the last value in a node ends. The end of a list is where the next thing begins."""
    if isinstance(node, yaml.ScalarNode) or not node.value:
        return node.end_mark.index
    below = node.value[-1]
    return _last(below[1] if isinstance(below, tuple) else below)


def _edited(text: str, entries: Sequence[Suppression]) -> str | None:
    newline = "\r\n" if "\r\n" in text else "\n"
    top = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(top, yaml.MappingNode):
        return None
    found = [v for k, v in top.value if k.value == "suppressions"]
    if not found:
        return (
            f"{text.rstrip()}{newline}{newline}suppressions:{newline}{_items(entries, 2, newline)}"
        )
    node = found[0]
    if not isinstance(node, yaml.SequenceNode):
        return None
    if node.flow_style:
        if node.value:
            return None
        line, _, rest = text[node.end_mark.index :].partition(newline)  # a comment stays there
        before = text[: node.start_mark.index].rstrip()
        return f"{before}{line.rstrip()}{newline}{_items(entries, 2, newline)}{rest}"
    end = text.find("\n", _last(node))
    head, tail = (text + newline, "") if end < 0 else (text[: end + 1], text[end + 1 :])
    return head + _items(entries, node.start_mark.column, newline) + tail


def add(raw: bytes | None, entries: Sequence[Suppression]) -> bytes | None:
    """`config.yml` with more suppressions, and otherwise as somebody wrote it, comments too. None
    if that cannot be done for certain: a person then adds them."""
    try:
        text = "version: 1\n" if raw is None else raw.decode("utf-8")
        old = consumer.parse(text.encode())
        new = _edited(text, entries)
        if new is None:
            return None
        read = consumer.parse(new.encode())
    except (ConfigError, yaml.YAMLError, UnicodeDecodeError):
        return None
    wanted = old.model_copy(update={"suppressions": [*old.suppressions, *entries]})
    return new.encode() if read == wanted else None
