"""Extract the vendored factors from Cloud Carbon Footprint's sources (ADR-0036).

Reads the TypeScript files of one CCF commit from a local directory and writes the JSON that
`core/factors.py` loads. It uses no network and never runs the sources: they are parsed as text, and
anything the small parser does not know stops the run. A human downloads the files first; the
commands are in `src/emissiongate/data/factors/README.md`.

    python scripts/extract_factors.py SOURCE_DIR            # writes the factors file
    python scripts/extract_factors.py SOURCE_DIR --check    # compares it with the shipped file
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "f584c549ee358d5980d36513267d007ecd3ee716"
OUTPUT = ROOT / "src" / "emissiongate" / "data" / "factors" / "ccf_aws_f584c54_all.json"
REPOSITORY = "https://github.com/cloud-carbon-footprint/cloud-carbon-footprint"
CONSTANTS = "packages/aws/src/domain/AwsFootprintEstimationConstants.ts"
NERC = "packages/core/src/FootprintEstimationConstants.ts"
TYPES = "packages/aws/src/lib/AWSInstanceTypes.ts"
PROCESSORS = "packages/core/src/compute/ComputeProcessorTypes.ts"
REGIONS = "packages/aws/src/lib/AWSRegions.ts"
# The files at COMMIT. Another commit's files must not be published under this one's name.
SHA256 = {
    CONSTANTS: "1a734462130929d412d2e6f29478029a2730fc2104dfce2b0c2ad13d399c4dc8",
    NERC: "9e06ffda61f6a0dbecfa2addf95c876c8fcb8c4db3227e39fd870401edbb0570",
    TYPES: "b656b4bd6bf6a22192509ccbed3f088b3a5f2c9ce476c626088957464a9340b7",
    PROCESSORS: "72f89f32544745a2974e34ddb90e773b2fa6a1e5af5369a4853b84a3cafaabcf",
    REGIONS: "a11de66daa6ae16b8aab9ec1c969eb4ab1e1b0dd8087d0b5f12070ff4d7c4fbb",
}
FILES = tuple(SHA256)

# EC2 families with an accelerator. CCF rates GPUs only: a type of these families without a GPU
# entry has an accelerator nobody rated, and its CPU alone would look like the whole machine.
ACCELERATED = re.compile(r"(p|g|gr|dl|trn|inf|f|vt)\d")
SCALARS = {
    "pue": "PUE_AVG",
    "memory_kwh_per_gb_hour": "MEMORY_COEFFICIENT",
    "networking_kwh_per_gb": "NETWORKING_COEFFICIENT",
    "ssd_wh_per_tb_hour": "SSDCOEFFICIENT",
    "hdd_wh_per_tb_hour": "HDDCOEFFICIENT",
    "min_watts_per_vcpu_fallback": "MIN_WATTS_AVG",
    "max_watts_per_vcpu_fallback": "MAX_WATTS_AVG",
    "server_expected_lifespan_hours": "SERVER_EXPECTED_LIFESPAN",
}
UNKNOWN = "COMPUTE_PROCESSOR_TYPES.UNKNOWN"
NOTES = [
    "CPU watts are per vCPU; GPU watts are per GPU (idle = min, 100% = max), as in CCF.",
    "Where an instance maps to several processors, CCF averages their watts; do the same.",
    "Processors in unrated_processors have no watts in CCF, which uses its average over all "
    "processors for them (min/max_watts_per_vcpu_fallback).",
    "Region factors are annual averages used as grid-intensity tier 3. US regions use NERC "
    "subregion factors.",
    "vCPU and memory come from CCF EC2_INSTANCE_TYPES and INSTANCE_FAMILY_TO_INSTANCE_TYPE_MAPPING;"
    " GPU type and count from INSTANCE_TYPE_GPU_PROCESSOR_MAPPING and GPU_INSTANCES_TYPES.",
    "rds_instance_types are the classes in CCF RDS_INSTANCE_TYPES whose EC2 type is known; vCPU, "
    "memory and processor are the EC2 type's, as in CCF's usage reports.",
    "burstable_baseline is CCF's baseline CPU share of the T types, from "
    "BURSTABLE_INSTANCE_BASELINE_UTILIZATION (percent there).",
    "redshift_instance_types are CCF REDSHIFT_INSTANCE_TYPES. CCF does not say their processor.",
    "excluded_instance_types are known to CCF and left out here, each with its reason.",
    "default_cpu_utilization is CCF's AVG_CPU_UTILIZATION_2020 (50%), used by the PR gate only for "
    "resources with no observed utilisation; it is an assumption and always reported as one.",
]


class ExtractError(Exception):
    """The sources are not in the form this script knows."""


_TOKEN = re.compile(
    r"""\s+|//[^\n]*|/\*.*?\*/|(?P<str>'[^'\n]*')|(?P<num>\d+(?:\.\d+)?)"""
    r"""|(?P<name>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)|(?P<op>[{}\[\]:,])""",
    re.S,
)


class _Reader:
    """One object literal: strings, numbers, names, arrays, objects and computed keys only."""

    def __init__(self, text: str, start: int, names: dict[str, object]) -> None:
        self.text, self.at, self.names = text, start, names
        self.kind = self.token = ""
        self._next()

    def _next(self) -> None:
        while True:
            m = _TOKEN.match(self.text, self.at)
            if not m:
                raise ExtractError(f"unexpected text {self.text[self.at : self.at + 40]!r}")
            self.at = m.end()
            if m.lastgroup:
                self.kind, self.token = m.lastgroup, m.group()
                return

    def _take(self, op: str) -> None:
        if self.kind != "op" or self.token != op:
            raise ExtractError(f"expected {op!r}, found {self.token!r}")
        if op != "}" or self.depth:
            self._next()

    depth = 0

    def _name(self) -> object:
        name = self.token
        if name not in self.names:
            raise ExtractError(f"unknown name {name!r}")
        self._next()
        return self.names[name]

    def value(self) -> object:
        if self.kind == "str":
            text = self.token[1:-1]
            self._next()
            return text
        if self.kind == "num":
            number = float(self.token)
            self._next()
            return number
        if self.kind == "name":
            return self._name()
        if self.token == "[":
            self._next()
            items = []
            while self.token != "]":
                items.append(self.value())
                if self.token != "]":
                    self._take(",")
            self._next()
            return items
        return self.object()

    def object(self) -> dict[str, object]:
        if self.token != "{":
            raise ExtractError(f"expected an object, found {self.token!r}")
        self.depth += 1
        self._next()
        out: dict[str, object] = {}
        while self.token != "}":
            if self.token == "[":
                self._next()
                key = str(self._name())
                self._take("]")
            elif self.kind in ("name", "str"):
                key = self.token.strip("'")
                self._next()
            else:
                raise ExtractError(f"unexpected key {self.token!r}")
            self._take(":")
            if key in out:
                raise ExtractError(f"{key!r} is given twice")
            out[key] = self.value()
            if self.token != "}":
                self._take(",")
        self.depth -= 1
        self._take("}")
        return out


def _object(text: str, before: str, names: dict[str, object]) -> dict:
    """The object literal that follows the one place where the pattern `before` matches."""
    found = list(re.finditer(before + r"\s*(?=\{)", text))
    if len(found) != 1:
        raise ExtractError(f"{before!r} is there {len(found)} times")
    return _Reader(text, found[0].end(), names).object()


def _const(text: str, name: str, names: dict[str, object]) -> dict:
    return _object(text, rf"export const {name}\b[^=]*=", names)


def _enum(text: str, name: str) -> dict[str, object]:
    m = re.search(rf"export enum {name} \{{(.*?)\n\}}", text, re.S)
    if not m:
        raise ExtractError(f"no enum {name}")
    return {f"{name}.{k}": v for k, v in re.findall(r"^\s*(\w+) = '([^']*)',", m[1], re.M)}


def _scalar(text: str, name: str) -> float:
    found = re.findall(rf"^\s*{name}: ([\d.]+),", text, re.M)
    if len(found) != 1:
        raise ExtractError(f"{name} is there {len(found)} times")
    return float(found[0])


def _whole(value: float, what: str) -> int:
    if value != int(value):
        raise ExtractError(f"{what} is not a whole number: {value}")
    return int(value)


def _number(value: float) -> float | int:
    return int(value) if value == int(value) else value


def _instance_types(text: str, names: dict[str, object]) -> tuple[dict, list[str], dict[str, str]]:
    """EC2 types, the RDS classes that have one, and what is left out with the reason."""
    shapes: dict[str, list[float]] = {}
    for table in ("EC2_INSTANCE_TYPES", "INSTANCE_FAMILY_TO_INSTANCE_TYPE_MAPPING"):
        for family, sizes in _const(text, table, names).items():
            for size, numbers in sizes.items():
                name = f"{family}.{size}"
                if name in shapes:
                    raise ExtractError(f"{name} is in two tables")
                shapes[name] = numbers
    cpu = _const(text, "INSTANCE_TYPE_COMPUTE_PROCESSOR_MAPPING", names)
    gpu = _const(text, "INSTANCE_TYPE_GPU_PROCESSOR_MAPPING", names)
    gpu_count = _const(text, "GPU_INSTANCES_TYPES", names)
    if set(gpu) != set(gpu_count):
        raise ExtractError("the two GPU tables name different types")
    types: dict[str, dict] = {}
    excluded: dict[str, str] = {}
    for name in sorted(shapes):
        vcpu, memory = shapes[name][:2]
        if name not in cpu:
            excluded[name] = "no processor in CCF"
        elif ACCELERATED.match(name) and name not in gpu:
            excluded[name] = "its accelerator has no power figure in CCF"
        elif "Apple" in cpu[name]:
            excluded[name] = "CCF's watts for it are a whole machine's, not one vCPU's"
        else:
            types[name] = {
                "vcpu": _whole(vcpu, f"vCPU of {name}"),
                "memory_gib": _number(memory),
                "cpu": cpu[name],
            }
            if name in gpu:
                [types[name]["gpu"]] = gpu[name]
                types[name]["gpu_count"] = _whole(gpu_count[name], f"GPUs of {name}")
    rds = []
    for name, vcpu in sorted(_const(text, "RDS_INSTANCE_TYPES", names).items()):
        ec2 = name.removeprefix("db.")
        if ec2 not in types:
            excluded[name] = f"no EC2 type {ec2} in CCF"
        elif types[ec2]["vcpu"] != vcpu:
            raise ExtractError(f"{name} has {vcpu} vCPU, {ec2} has {types[ec2]['vcpu']}")
        else:
            rds.append(name)
    return types, rds, excluded


def _redshift(text: str, names: dict[str, object]) -> dict:
    return {
        f"{family}.{size}": {
            "vcpu": _whole(vcpu, f"vCPU of {family}.{size}"),
            "memory_gib": _number(memory),
            "cpu": [names[UNKNOWN]],
        }
        for family, sizes in sorted(_const(text, "REDSHIFT_INSTANCE_TYPES", {}).items())
        for size, (vcpu, memory) in sorted(sizes.items())
    }


def extract(source: Path) -> dict:
    raw = {name: (source / Path(name).name).read_bytes() for name in FILES}
    found = {name: hashlib.sha256(data).hexdigest() for name, data in raw.items()}
    if wrong := sorted(name for name in FILES if found[name] != SHA256[name]):
        raise ExtractError(f"not the files of commit {COMMIT[:7]}: {', '.join(wrong)}")
    text = {name: data.decode("utf-8") for name, data in raw.items()}
    names = _enum(text[PROCESSORS], "COMPUTE_PROCESSOR_TYPES")
    for name, items in re.findall(r"export const (\w+) = \[(.*?)\]", text[PROCESSORS], re.S):
        names[name] = [names[x] for x in re.findall(r"[\w.]+", items)]
    constants = text[CONSTANTS]
    low = _object(constants, "MIN_WATTS_BY_COMPUTE_PROCESSOR:", names)
    high = _object(constants, "MAX_WATTS_BY_COMPUTE_PROCESSOR:", names)
    if set(low) != set(high):
        raise ExtractError("the min and max watts name different processors")
    cpus = constants.index("// CPUs"), constants.index("// GPUs")
    cpu_names = {
        names[n]
        for n in re.findall(r"\[(COMPUTE_PROCESSOR_TYPES\.\w+)\]", constants[cpus[0] : cpus[1]])
    }
    types, rds, excluded = _instance_types(text[TYPES], names)
    baseline = _const(text[TYPES], "BURSTABLE_INSTANCE_BASELINE_UTILIZATION", names)
    if missing := set(baseline) - set(types):
        raise ExtractError(f"burstable types that CCF does not describe: {sorted(missing)}")
    redshift = _redshift(text[TYPES], names)
    if double := set(redshift) & set(types):
        raise ExtractError(f"Redshift and EC2 types with one name: {sorted(double)}")
    used = {p for t in types.values() for p in t["cpu"]} | {names[UNKNOWN]}
    # CCF takes the median, not the average, when a type may run on one of these two.
    median = {"Sandy Bridge", "Ivy Bridge"}
    if any(len(t["cpu"]) > 1 and median & set(t["cpu"]) for t in types.values()):
        raise ExtractError("a type needs the median over its processors; core averages them")
    if missing := {t["gpu"] for t in types.values() if "gpu" in t} - set(low):
        raise ExtractError(f"GPUs without watts: {sorted(missing)}")

    nerc = _const(text[NERC], "US_NERC_REGIONS_EMISSIONS_FACTORS", {})
    regions = _enum(text[REGIONS], "AWS_REGIONS")
    nerc_names = {f"US_NERC_REGIONS_EMISSIONS_FACTORS.{k}": (k, v) for k, v in nerc.items()}
    grid = {}
    for region, value in _const(
        constants, "AWS_EMISSIONS_FACTORS_METRIC_TON_PER_KWH", regions | nerc_names
    ).items():
        subregion, tonnes = value if isinstance(value, tuple) else (None, value)
        grid[region.lower() if region == "Unknown" else region] = {
            "t_per_kwh": tonnes,
            "g_per_kwh": round(tonnes * 1e6, 4),
            "basis": f"US NERC {subregion}" if subregion else "regional annual",
        }
    return {
        "_provenance": {
            "source": "Cloud Carbon Footprint (Thoughtworks), Apache-2.0",
            "repository": REPOSITORY,
            "commit": COMMIT,
            "files": list(FILES),
            "sha256": found,
            "extracted_by": "scripts/extract_factors.py, not hand-typed; see factors/README.md",
            "synthetic": False,
        },
        "constants": {k: _scalar(constants, name) for k, name in SCALARS.items()}
        | {"default_cpu_utilization": _scalar(constants, "AVG_CPU_UTILIZATION_2020") / 100},
        "replication_factors": {
            k: _whole(v, k) for k, v in _object(constants, "REPLICATION_FACTORS:", {}).items()
        },
        "processors": {
            name: {
                "min_watts": low[name],
                "max_watts": high[name],
                "kind": "cpu" if name in cpu_names else "gpu",
            }
            for name in low
        },
        "unrated_processors": sorted(used - set(low)),
        "instance_types": types,
        "rds_instance_types": rds,
        "redshift_instance_types": redshift,
        "burstable_baseline": {k: v / 100 for k, v in baseline.items()},
        "excluded_instance_types": excluded,
        "regions": grid,
        "_notes": NOTES,
    }


def render(data: dict) -> str:
    """One entry per line, so a new extraction gives a diff a person can read."""
    parts = []
    for key, value in data.items():
        if isinstance(value, dict | list) and value:
            items = (
                [f"{json.dumps(k)}: {json.dumps(v)}" for k, v in value.items()]
                if isinstance(value, dict)
                else [json.dumps(v) for v in value]
            )
            ends = "{}" if isinstance(value, dict) else "[]"
            body = ",\n    ".join(items)
            parts.append(f"  {json.dumps(key)}: {ends[0]}\n    {body}\n  {ends[1]}")
        else:
            parts.append(f"  {json.dumps(key)}: {json.dumps(value)}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract the vendored factors from CCF sources")
    parser.add_argument("source", type=Path, help="directory with the downloaded CCF files")
    parser.add_argument("--check", action="store_true", help="compare, write nothing")
    args = parser.parse_args(argv)
    try:
        text = render(extract(args.source))
    except (ExtractError, OSError, ValueError) as exc:
        sys.stderr.write(f"extract_factors: {exc}\n")
        return 1
    if args.check:
        same = OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8") == text
        sys.stdout.write(f"{OUTPUT.name}: {'unchanged' if same else 'DIFFERENT'}\n")
        return 0 if same else 1
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(f"wrote {OUTPUT}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
