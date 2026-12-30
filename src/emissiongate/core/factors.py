"""Vendored Cloud Carbon Footprint coefficients, each returned with its provenance.

Every coefficient used anywhere in EmissionGate comes through this module (AGENTS.md invariant 5).
Unknown instance types, processors or regions raise `FactorNotFound`; nothing is defaulted. A
processor that the file lists as unrated gets CCF's published average, `InstanceSpec.rated` says so,
and so does the comment (METHODOLOGY §1).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Literal

from emissiongate.contracts import Provenance

FACTORS_FILE = "ccf_aws_f584c54_all.json"
# Second values for the grid, for the range of a figure only (ADR-0042, ADR-0074).
OTHER_GRID_FILE = "ember_grid.json"
US_GRID_FILE = "egrid_grid.json"
WHOLE_MACHINE = "Apple"  # CCF's watts for it are not of one vCPU (ADR-0036)
ARM_PREFIXES = ("AWS Graviton", "Nvidia Grace")
UNKNOWN = "Unknown"  # CCF's name for a processor nobody has said; it is in unrated_processors
# How a managed service names the EC2 type its node runs on (METHODOLOGY §1).
_SERVICE_NAME = re.compile(
    r"(?:(?:db|cache|ml|kafka|express)\.)?(?P<ec2>[^.]+\.[^.]+?)(?:\.(?:search|elasticsearch))?"
)


# A Fargate task has no machine type: its name here is its size, in CPU units and MiB.
_FARGATE = re.compile(r"fargate(?P<arm>-arm64)?\.(?P<cpu>[0-9]{3,5})-(?P<mib>[0-9]{3,6})")


class FactorNotFound(LookupError):
    """A coefficient the methodology needs is not in the vendored factors file."""


@dataclass(frozen=True)
class Sourced[T]:
    value: T
    provenance: Provenance


@dataclass(frozen=True)
class InstanceSpec:
    instance_type: str
    vcpu: float
    memory_gib: float
    processors: tuple[str, ...]
    min_watts_per_vcpu: float  # averaged over processors, as CCF does
    max_watts_per_vcpu: float
    gpu: str | None
    gpu_count: int
    gpu_min_watts: float
    gpu_max_watts: float
    arch: Literal["x86_64", "arm64"]
    rated: bool = True  # False: a processor CCF does not rate, so the watts are CCF's average
    baseline_cpu: float | None = None  # share of a burstable type's vCPUs it can use for good

    @property
    def burstable(self) -> bool:
        return self.baseline_cpu is not None

    @property
    def family(self) -> str:
        return self.instance_type.rsplit(".", 1)[0]

    @property
    def size(self) -> str:
        return self.instance_type.rsplit(".", 1)[1]


def default_factors_dir() -> Path:
    """The factors shipped in the package (ADR-0026). config.py may pass another path."""
    return Path(str(files("emissiongate"))) / "data" / "factors"


class Factors:
    """Read-only view of one vendored factors file."""

    def __init__(
        self,
        data: dict,
        file_name: str = FACTORS_FILE,
        other_grid: dict | None = None,
        us_grid: dict | None = None,
    ) -> None:
        self._data = data
        self._other_grid = other_grid
        self._us_grid = us_grid  # None: as before methodology 1.3, no second value in the US
        meta = data["_provenance"]
        self.commit: str = meta["commit"]
        self.file_name = file_name
        self.short_sha = self.commit[:7]
        self.source = f"ccf@{self.short_sha}"

    @classmethod
    def load(cls, path: Path | None = None) -> Factors:
        path = path or default_factors_dir() / FACTORS_FILE
        if not path.exists():
            raise FactorNotFound(f"factors file not found: {path}")
        grids = [path.with_name(name) for name in (OTHER_GRID_FILE, US_GRID_FILE)]
        for other in grids:
            if not other.exists():
                raise FactorNotFound(f"grid file not found: {other}")
        return cls(
            json.loads(path.read_text(encoding="utf-8")),
            path.name,
            *(json.loads(other.read_text(encoding="utf-8")) for other in grids),
        )

    def without_us_grid(self) -> Factors:
        """What the versions before methodology 1.3 had, with its hash, to replay their runs."""
        return Factors(self._data, self.file_name, self._other_grid)

    # ---- provenance ----------------------------------------------------------------------------

    @property
    def version(self) -> str:
        return self.commit

    @property
    def sha256(self) -> str:
        """Of what was read: two versions of the engine can have the same CCF commit."""
        read = [self._data, self._other_grid]
        if self._us_grid is not None:
            read.append(self._us_grid)
        text = json.dumps(read, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()

    def provenance(self, tier: Literal["vendored", "annual"] = "vendored") -> Provenance:
        return Provenance(source=self.source, version=self.commit, tier=tier)

    # ---- constants -----------------------------------------------------------------------------

    def constant(self, name: str) -> Sourced[float]:
        try:
            value = float(self._data["constants"][name])
        except KeyError as exc:
            raise FactorNotFound(f"constant {name!r} not in {self.file_name}") from exc
        return Sourced(value, self.provenance())

    def pue(self) -> Sourced[float]:
        return self.constant("pue")

    def replication(self, key: str) -> Sourced[int]:
        try:
            value = int(self._data["replication_factors"][key])
        except KeyError as exc:
            raise FactorNotFound(f"replication factor {key!r} not in {self.file_name}") from exc
        return Sourced(value, self.provenance())

    # ---- processors and instances --------------------------------------------------------------

    def processor(self, name: str) -> Sourced[tuple[float, float, str]]:
        try:
            p = self._data["processors"][name]
        except KeyError as exc:
            raise FactorNotFound(f"processor {name!r} not in {self.file_name}") from exc
        return Sourced((float(p["min_watts"]), float(p["max_watts"]), p["kind"]), self.provenance())

    def processor_watts(self, names: list[str] | tuple[str, ...]) -> Sourced[tuple[float, float]]:
        """Average min and max watts over several processors, as CCF does.

        For a processor that CCF names but does not rate, CCF uses its average over all processors.
        """
        if not names:
            raise FactorNotFound("no processors given")
        mins, maxs = [], []
        for name in names:
            if name in self._data["unrated_processors"]:
                lo = self.constant("min_watts_per_vcpu_fallback").value
                hi = self.constant("max_watts_per_vcpu_fallback").value
            else:
                lo, hi, _ = self.processor(name).value
            mins.append(lo)
            maxs.append(hi)
        return Sourced((sum(mins) / len(mins), sum(maxs) / len(maxs)), self.provenance())

    def cpu_options(self, instance_type: str) -> Sourced[tuple[tuple[float, float], ...]]:
        """Watts per vCPU at no and at full load, of each processor the type may run on. For one
        that CCF does not rate: of every processor it does rate, since its average is used."""
        spec = self.instance(instance_type).value
        if spec.rated:
            found = [self.processor(p).value[:2] for p in spec.processors]
        else:
            found = [
                (float(p["min_watts"]), float(p["max_watts"]))
                for name, p in self._data["processors"].items()
                if p["kind"] == "cpu" and name != WHOLE_MACHINE
            ]
        return Sourced(tuple(dict.fromkeys(found)), self.provenance())

    def has_instance(self, instance_type: str) -> bool:
        return (
            self._ec2_type(instance_type) in self._data["instance_types"]
            or instance_type in self._data["redshift_instance_types"]
            or _FARGATE.fullmatch(instance_type) is not None
        )

    def instance_types(self) -> list[str]:
        """Every EC2 type and every RDS class with figures. Other services' names are read too
        (`instance`), but CCF does not list which types they offer."""
        return sorted([*self._data["instance_types"], *self._data["rds_instance_types"]])

    @staticmethod
    def _ec2_type(name: str) -> str:
        m = _SERVICE_NAME.fullmatch(name)
        return m["ec2"] if m else name

    def instance(self, instance_type: str) -> Sourced[InstanceSpec]:
        ec2 = self._ec2_type(instance_type)
        fargate = _FARGATE.fullmatch(instance_type)
        try:
            raw = (
                {
                    "vcpu": int(fargate["cpu"]) / 1024,
                    "memory_gib": int(fargate["mib"]) / 1024,
                    "cpu": [UNKNOWN],
                }
                if fargate
                else self._data["redshift_instance_types"].get(instance_type)
                or self._data["instance_types"][ec2]
            )
        except KeyError as exc:
            excluded = self._data["excluded_instance_types"]
            why = excluded.get(instance_type) or excluded.get(ec2)
            raise FactorNotFound(
                f"instance type {instance_type!r}: {why}"
                if why
                else f"instance type {instance_type!r} not in {self.file_name}"
            ) from exc
        processors = tuple(raw["cpu"])
        lo, hi = self.processor_watts(processors).value
        gpu = raw.get("gpu")
        gpu_count = 0
        if gpu:
            if "gpu_count" not in raw:
                raise FactorNotFound(f"instance type {instance_type!r} has a GPU but no gpu_count")
            gpu_count = int(raw["gpu_count"])
        gpu_lo = gpu_hi = 0.0
        if gpu:
            gpu_lo, gpu_hi, _ = self.processor(gpu).value
        arch: Literal["x86_64", "arm64"] = (
            "arm64"
            if all(p.startswith(ARM_PREFIXES) for p in processors) or (fargate and fargate["arm"])
            else "x86_64"
        )
        spec = InstanceSpec(
            instance_type=instance_type,
            vcpu=raw["vcpu"],
            memory_gib=float(raw["memory_gib"]),
            processors=processors,
            min_watts_per_vcpu=lo,
            max_watts_per_vcpu=hi,
            gpu=gpu,
            gpu_count=gpu_count,
            gpu_min_watts=gpu_lo,
            gpu_max_watts=gpu_hi,
            arch=arch,
            rated=not set(processors) & set(self._data["unrated_processors"]),
            baseline_cpu=self._data["burstable_baseline"].get(ec2),
        )
        return Sourced(spec, self.provenance())

    def assumed_cpu(self, instance_type: str) -> Sourced[float]:
        """CPU load of a resource nobody has measured: CCF's average, and for a burstable type the
        baseline it can keep up, as CCF does (METHODOLOGY §3b)."""
        baseline = self.instance(instance_type).value.baseline_cpu
        if baseline is not None:
            return Sourced(baseline, self.provenance())
        return self.constant("default_cpu_utilization")

    # ---- regions -------------------------------------------------------------------------------

    def region_g_per_kwh(self, region: str) -> Sourced[float]:
        """Annual grid intensity (tier `annual`). `unknown` is not accepted as a fallback."""
        if region == "unknown":
            raise FactorNotFound("region 'unknown' is not a real region; refusing to default")
        try:
            value = float(self._data["regions"][region]["g_per_kwh"])
        except KeyError as exc:
            raise FactorNotFound(f"region {region!r} not in {self.file_name}") from exc
        return Sourced(value, self.provenance("annual"))

    def other_g_per_kwh(self, region: str) -> Sourced[float] | None:
        """The second annual grid intensity, or None: there is none that can be compared.
        Only for the range of a figure (core/uncertainty.py), never in place of the first."""
        if self._other_grid is None:
            raise FactorNotFound(f"{OTHER_GRID_FILE} was not loaded")
        if region in self._other_grid["excluded_regions"]:
            return self._us_g_per_kwh(region)
        try:
            found = self._other_grid["regions"][region]
        except KeyError as exc:
            raise FactorNotFound(f"region {region!r} not in {OTHER_GRID_FILE}") from exc
        meta = self._other_grid["_provenance"]
        source = f"ember@{found['year']}"
        version = f"{meta['retrieved']} sha256:{meta['sha256'][:12]}"
        return Sourced(
            float(found["g_per_kwh"]), Provenance(source=source, version=version, tier="annual")
        )

    def _us_g_per_kwh(self, region: str) -> Sourced[float] | None:
        """EPA's for the subregion. CCF's is EPA's too, for a larger NERC region (ADR-0074)."""
        if self._us_grid is None or region in self._us_grid["excluded_regions"]:
            return None
        try:
            found = self._us_grid["regions"][region]
        except KeyError as exc:
            raise FactorNotFound(f"region {region!r} not in {US_GRID_FILE}") from exc
        meta = self._us_grid["_provenance"]
        version = f"{meta['commit'][:7]} sha256:{meta['sha256'][:12]}"
        return Sourced(
            float(found["g_per_kwh"]),
            Provenance(source=f"egrid@{found['year']}", version=version, tier="annual"),
        )

    def has_region(self, region: str) -> bool:
        return region != "unknown" and region in self._data["regions"]


@lru_cache(maxsize=4)
def load_default() -> Factors:
    return Factors.load()
