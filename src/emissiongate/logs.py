"""What goes to standard error (ADR-0061): one line for each event of the ledger with `EG_LOG=json`,
and warnings always. Nothing here opens a connection.

An event is shown by a list of fields that may be, so a new one stays out until somebody adds it.
Names of people, repositories and resources, reasons, error texts and paths are not in the list: the
ledger has them. Whatever is printed also goes through `redacted`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, TextIO

FIELDS = (
    "run_id",
    "seq",
    "ts",
    "state",
    "agent",
    "kind",
    "tool",
    "model",
    "prompt_tokens",
    "completion_tokens",
    "duration_ms",
    "attempt",
    "payload_sha256",
)
# Of an event's detail: numbers and yes or no, and words of ours under these names.
WORDS = (
    "status",
    "conclusion",
    "code",
    "side",
    "plan_source",
    "data_origin",
    "tier",
    "methodology",
    "template",
    "mode",
)
WORD = re.compile(r"[A-Za-z0-9 _.:-]{1,100}")  # an export can be of a ledger that others made
KEY = re.compile(r"[a-z0-9_]{1,60}")
REMOVED = "[removed]"
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|APIKEY|(^|_)KEY(_|$)", re.I)
SECRET = re.compile(
    r"gh[a-z]_[A-Za-z0-9]{16,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    # GitLab
    r"|\b(?:glpat|glcbt|gldt|glrt|glrtr|glptt|glft|glimt|glagent|gloas|glsoat|glffct|glwt)"
    r"-[A-Za-z0-9_.-]{16,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|eyJ[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{1,9000}\.[A-Za-z0-9_-]*"  # a JSON web token
    r"|(?i:(?<=bearer )|(?<=basic )|(?<=token ))[A-Za-z0-9._~+/=-]{12,}"
    r"|(?<=://)[^/\s@]{1,500}@"  # a user name and password in an address
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    re.S,
)


def redacted(text: str, environ: Mapping[str, str] | None = None) -> str:
    """Without what looks like a credential, and without the values of the environment's secrets."""
    env = os.environ if environ is None else environ
    values = {v for k, v in env.items() if len(v) >= 8 and SECRET_NAME.search(k)}
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, REMOVED)
    return SECRET.sub(REMOVED, text)


def shown(event: Mapping[str, Any]) -> dict[str, Any]:
    """What may be said of a ledger event outside the ledger."""
    out = {
        k: v
        for k in FIELDS
        if isinstance(v := event.get(k), int) or (isinstance(v, str) and WORD.fullmatch(v))
    }
    for key, value in dict(event.get("detail") or {}).items():
        word = isinstance(value, str) and key in WORDS and WORD.fullmatch(value)
        if KEY.fullmatch(key) and (isinstance(value, bool | int | float) or word):
            out[f"detail.{key}"] = value
    return out


class _Json(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        said: dict[str, Any] = {"level": record.levelname.lower(), "logger": record.name}
        event = getattr(record, "event", None)
        if event is not None:
            said |= {"type": "emissiongate.event", **shown(event.model_dump(mode="json"))}
        else:
            at = datetime.fromtimestamp(record.created, UTC).isoformat()
            said |= {"type": "emissiongate.log", "ts": at, "message": record.getMessage()}
        if record.exc_info and record.exc_info[0]:
            said["error"] = record.exc_info[0].__name__
        clean = {k: redacted(v) if isinstance(v, str) else v for k, v in said.items()}
        return json.dumps(clean, sort_keys=True, allow_nan=False, default=str)


class _Plain(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redacted(super().format(record))


def setup(stream: TextIO, kind: str | None = None) -> None:
    """Write logs to `stream`. `kind`: `json`, or nothing for warnings as plain text."""
    kind = os.environ.get("EG_LOG", "") if kind is None else kind
    if kind not in ("", "json"):
        raise ValueError(f"EG_LOG must be json or nothing, not {kind[:40]!r}")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_Json() if kind else _Plain("%(levelname)s: %(message)s"))
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "emissiongate", False)]:
        root.removeHandler(old)
    handler.emissiongate = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    # Only our own: other libraries say addresses and names at this level.
    logging.getLogger("emissiongate").setLevel(logging.INFO if kind else logging.WARNING)
    sys.excepthook = _crash


def _crash(kind: type[BaseException], exc: BaseException, trace: TracebackType | None) -> None:
    """What Python prints when nothing caught an error, through the same filter."""
    sys.stderr.write(redacted("".join(traceback.format_exception(kind, exc, trace))))
