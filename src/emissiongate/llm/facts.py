"""What a prompt may contain (ADR-0051). Names, tags and tool output come from a repository, so
whoever writes them would write to the model. A prompt gets a name only in a plain form, a tag only
with a value from a list, and an error only as one of the summaries OpenTofu itself has. The model
can still only choose among allowed values: this keeps it from being talked into one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}")
OTHER = "other"
TAGS: dict[str, frozenset[str]] = {
    "Environment": frozenset(
        {"dev", "development", "test", "qa", "staging", "sandbox", "prod", "production", "live"}
    ),
    "ScheduleOk": frozenset({"true", "false"}),
    "Criticality": frozenset({"low", "medium", "high", "prod-critical"}),
}
SUMMARIES = (
    "Argument or block definition required",
    "Error parsing time",
    "Incorrect attribute value type",
    "Invalid expression",
    "Invalid function argument",
    "Invalid reference",
    "Invalid value for variable",
    "Missing required argument",
    "Reference to undeclared input variable",
    "Reference to undeclared resource",
    "Unsupported argument",
    "Unsupported attribute",
    "Unsupported block type",
    "expected instance_type to be one of",
)
COMMANDS = ("tofu fmt", "tofu init", "tofu validate", "tofu plan", "tofu show")


def nameable(resource_id: str) -> bool:
    """Whether a name may be in a prompt. If not, the rules decide without a model."""
    return ID.fullmatch(resource_id) is not None


def tags(given: Mapping[str, str]) -> dict[str, str]:
    """The tags that matter for a choice. A value that is not known is not repeated."""
    return {
        key: value if (value := given[key].strip().casefold()) in known else OTHER
        for key, known in TAGS.items()
        if key in given
    }


def plan_errors(stderr: str) -> list[str]:
    """OpenTofu's own words for what is wrong, without the code or the values around them."""
    return [s for s in SUMMARIES if s.casefold() in stderr.casefold()] or ["another error"]


def command(text: str) -> str:
    return next((c for c in COMMANDS if text.startswith(c)), "tofu")
