"""Write docs/CONFIG_REFERENCE.md from the schema of config.yml and the defaults (ADR-0064).

python scripts/config_reference.py           # write it
python scripts/config_reference.py --check   # exit 1 if it is not what the schema says
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from emissiongate.config import PACKAGE_DATA, load_yaml
from emissiongate.core.consumer import schema

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "CONFIG_REFERENCE.md"
HEAD = (
    "# Configuration reference\n\n"
    "Every key of `.emissiongate/config.yml`, and of an organisation's `config.yml`, which has the "
    "same format. How they work together, with examples: [Configuration](CONFIGURATION.md). "
    "Ready-made settings: [Policy cookbook](POLICY_COOKBOOK.md).\n\n"
    "This page is made from the [schema](../src/emissiongate/data/config.schema.json) and the "
    "package's [defaults](../src/emissiongate/data/policy.yaml) by `scripts/config_reference.py`. "
    "An unknown key, a wrong type or a value out of range is an error, never a default. "
    "`emissiongate config validate FILE` finds them all.\n"
)
SECTIONS = (  # (definition, where it goes in the file)
    ("Gate", "gate"),
    ("Approval", "gate.approval, and approval of a rule"),
    ("Approvers", "approvers of an approval"),
    ("Rule", "gate.rules, each"),
    ("BreakGlass", "gate.break_glass"),
    ("Limits", "limits"),
    ("Sweep", "sweep"),
    ("QuietHours", "sweep.quiet_hours, each"),
    ("ProtectedTag", "protected_tags, each"),
    ("Suppression", "suppressions, each"),
    ("ProjectConfig", "projects, each"),
)


def _value(value: Any) -> str:
    return f"`{json.dumps(value, ensure_ascii=False)}`"


def _kind(node: dict[str, Any]) -> str:
    if "$ref" in node:
        return "[mapping](#{})".format(_anchor(node["$ref"].rsplit("/", 1)[1]))
    if "const" in node:
        return _value(node["const"])
    if "enum" in node:
        return " or ".join(_value(v) for v in node["enum"])
    if "anyOf" in node:
        return " or ".join(_kind(n) for n in node["anyOf"])
    kind = node["type"]
    if kind == "array":
        low, high = node.get("minItems"), node.get("maxItems")
        many = f"{low} × " if low is not None and low == high else "list of "
        return f"{many}{_kind(node['items'])}" + (
            f", at most {high}" if high and low != high else ""
        )
    if kind in ("number", "integer"):
        low, high = node.get("minimum"), node.get("maximum")
        name = "whole number" if kind == "integer" else "number"
        if high is not None and high < 1e9:
            return f"{name}, {low:g} to {high:g}"
        return f"{name}, {low:g} or more" if low is not None else name
    if node.get("format") == "date":
        return "date"
    return {"string": "text", "boolean": "`true` or `false`"}[kind]


def _anchor(definition: str) -> str:
    title = dict(SECTIONS)[definition]
    return title.replace(".", "").replace(",", "").replace("_", "_").replace(" ", "-").lower()


def _default(key: str, node: dict[str, Any], required: bool, inherited: dict[str, Any]) -> str:
    if required:
        return "**must be given**"
    if key in inherited:
        found = inherited[key]
        if isinstance(found, (dict, list)) and len(json.dumps(found)) > 60:
            return "see [the package](../src/emissiongate/data/policy.yaml)"
        return _value(found)
    default = node.get("default")
    shown = default is not None and not isinstance(default, dict) and default != []
    return _value(default) if shown else "—"


def _table(node: dict[str, Any], inherited: dict[str, Any]) -> str:
    rows = ["| Key | Value | Default | Meaning |", "|---|---|---|---|"]
    for key, sub in node["properties"].items():
        said = sub.get("description")
        if not said:
            raise SystemExit(f"{key} has no description in the schema")
        needed = key in node.get("required", ())
        cells = (f"`{key}`", _kind(sub), _default(key, sub, needed, inherited), said)
        rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return "\n".join(rows) + "\n"


def page() -> str:
    doc, policy = json.loads(schema()), load_yaml(PACKAGE_DATA / "policy.yaml")
    top = {
        k: v for k, v in policy.items() if k in doc["properties"] and k not in ("version", "gate")
    }
    out = [HEAD, "## The file\n", _table(doc, top)]
    if missing := set(doc["$defs"]) - {name for name, _ in SECTIONS}:
        raise SystemExit(f"no section for {sorted(missing)}")
    for name, title in SECTIONS:
        node = doc["$defs"][name]
        about = (
            "How the check is decided." if name == "Gate" else " ".join(node["description"].split())
        )
        out += [
            f"## {title}\n",
            about + "\n",
            _table(node, policy["gate"] if name == "Gate" else {}),
        ]
    return "\n".join(out)


def main() -> int:
    text = page()
    if "--check" in sys.argv[1:]:
        return int(not PAGE.is_file() or PAGE.read_text(encoding="utf-8") != text)
    PAGE.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
