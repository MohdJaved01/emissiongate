"""What the sweep may open as a pull request, and when (ADR-0068). Pure: whoever calls it reads the
code host and the clock.

Every question here is asked before a write. What is not known is a no.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, get_args
from zoneinfo import ZoneInfo

from emissiongate.contracts import Intervention
from emissiongate.core.policyfile import QuietHours, Sweep

PREFIX = "emissiongate/"
FEEDBACK = f"{PREFIX}feedback-"
WEEK = timedelta(days=7)
MAX_AGE = timedelta(days=7)  # of a run: what it measured is that old
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Rejection = Literal["eg/false-positive", "eg/needs-context", "eg/wrong-fix"]
REJECTIONS: tuple[Rejection, ...] = get_args(Rejection)

Outcome = Literal["open", "merged", "closed"]


@dataclass(frozen=True)
class Opened:
    """One of the sweep's pull requests, as the code host has it."""

    number: int
    branch: str
    outcome: Outcome
    created_at: datetime
    labels: tuple[str, ...] = ()
    closed_at: datetime | None = None
    head_sha: str = ""
    body: str = ""
    url: str = ""


def branch(directory: str, resource_id: str, intervention: Intervention, address: str) -> str:
    """The branch of one fix. The same for every run, so a second pull request is noticed. The hash
    tells apart two projects that have a resource of the same name, and holds the marker to the
    address: it is long enough that nobody finds a second text for it."""
    about = f"{directory}\n{resource_id}\n{intervention}\n{address}"
    key = hashlib.sha256(about.encode()).hexdigest()[:32]
    name = re.sub(r"[^a-z0-9]+", "-", resource_id.lower()).strip("-")[:60] or "resource"
    return f"{PREFIX}{intervention.replace('_', '-')}-{name}-{key}"


def git_blob(content: bytes) -> str:
    """The name that git gives a file with this content."""
    return hashlib.sha1(b"blob %d\0" % len(content) + content, usedforsecurity=False).hexdigest()


def quiet(hours: Iterable[QuietHours], now: datetime) -> bool:
    """Whether `now` is in any of the quiet hours. An end before the start is on the next day, and
    belongs to the day it started on."""
    for q in hours:
        local = now.astimezone(ZoneInfo(q.time_zone))
        at, start, end = local.strftime("%H:%M"), q.start, q.end
        today, before = DAYS[local.weekday()], DAYS[(local.weekday() - 1) % 7]
        if start < end:
            if today in q.days and start <= at < end:
                return True
        elif (today in q.days and at >= start) or (before in q.days and at < end):
            return True
    return False


def room(rules: Sweep, ours: Iterable[Opened], now: datetime) -> tuple[int, str]:
    """(how many may be opened now, what limits it)."""
    ours = [o for o in ours if not o.branch.startswith(FEEDBACK)]  # those change no resource
    is_open = rules.max_open - sum(1 for o in ours if o.outcome == "open")
    week = rules.max_per_week - sum(1 for o in ours if o.created_at > now - WEEK)
    if is_open <= week:
        return max(is_open, 0), f"sweep.max_open is {rules.max_open}"
    return max(week, 0), f"sweep.max_per_week is {rules.max_per_week}"


def stopped(rules: Sweep, now: datetime) -> str | None:
    """Why nothing at all may be opened."""
    if not rules.pull_requests:
        return "the configuration does not allow it (sweep.pull_requests)"
    if quiet(rules.quiet_hours, now):
        return "it is quiet hours (sweep.quiet_hours)"
    return None


def seen_before(name: str, ours: Iterable[Opened]) -> str | None:
    """Why a fix is not proposed again. A merged one does not count: the code has changed since,
    and the run is of the code as it is now."""
    for o in ours:
        if o.branch == name and o.outcome == "open":
            return f"#{o.number} is open for it"
    for o in ours:
        if o.branch == name and o.outcome == "closed":
            return f"somebody closed #{o.number} without merging it"
    return None


def too_soon(
    resource: tuple[str, str, str], ours: Iterable[Opened], measured_from: datetime
) -> str | None:
    """Why a fix has to wait: a part of its loads is from before a merged fix, when the resource
    was another. `resource`: its directory, name and address. `measured_from`: the first hour of
    those loads. The name of the branch says what was merged: anybody can edit the text."""
    directory, rid, address = resource
    names = {branch(directory, rid, kind, address) for kind in get_args(Intervention)}
    for o in ours:
        if o.outcome != "merged" or o.closed_at is None or o.closed_at <= measured_from:
            continue
        if o.branch in names:
            return (
                f"#{o.number} changed it on {o.closed_at:%Y-%m-%d}, and its loads begin on "
                f"{measured_from:%Y-%m-%d}: measure it again later"
            )
    return None


def touches(directory: str, changed: Iterable[str]) -> list[str]:
    """Files that changed and may matter to what was planned in `directory`. A module can be
    anywhere in the repository, so every OpenTofu file counts, and everything in the directory."""
    inside = f"{directory}/" if directory else ""
    code = (".tf", ".tf.json", ".tofu", ".tofu.json", ".tfvars", ".tfvars.json")
    return sorted(p for p in changed if p.startswith(inside) or p.endswith(code))


@dataclass(frozen=True)
class Marker:
    """What a pull request is about, as a comment at the end of its text that nobody sees."""

    directory: str
    resource_id: str
    intervention: Intervention
    address: str


_MARKER = re.compile(r"<!-- emissiongate-fix (\{[^\r\n<>]{1,2000}\}) -->")


def write_marker(m: Marker) -> str:
    doc = json.dumps({"fix": [m.directory, m.resource_id, m.intervention, m.address]})
    for char in "<>-":  # none of them can end the comment
        doc = doc.replace(char, f"\\u{ord(char):04x}")
    return f"<!-- emissiongate-fix {doc} -->"


def read_marker(body: str, name: str) -> Marker | None:
    """What a pull request from the branch `name` is about, or None. Anybody can edit the text, so
    it only counts if the name of the branch follows from it."""
    for found in reversed(_MARKER.findall(body)):
        try:
            directory, rid, kind, address = json.loads(found)["fix"]
        except (ValueError, KeyError, TypeError):
            continue
        if not all(isinstance(x, str) for x in (directory, rid, kind, address)):
            continue
        if kind not in get_args(Intervention) or name != branch(directory, rid, kind, address):
            continue
        return Marker(directory, rid, kind, address)
    return None


def policy_key(raw: dict) -> str:
    """A hash of what decides which fixes there are. The limits here, the gate's thresholds and the
    suppressions are not in it: they are asked again, or do not matter to a fix."""
    apart = ("gate", "llm", "sweep", "ceilings")
    text = json.dumps({k: v for k, v in raw.items() if k not in apart}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def rejected(o: Opened) -> Rejection | None:
    """The label that says why somebody closed it, if exactly one does."""
    found = [x for x in REJECTIONS if x in o.labels]
    return found[0] if o.outcome == "closed" and len(found) == 1 else None
