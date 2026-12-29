"""Utilisation series: one file for each resource, one value for each hour (GATE §3, ADR-0069).

The gate and the sweep read the customer's own series, or the demo's. Every file says which it is.
Nothing in a file is guessed: one that does not fit is refused.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    model_validator,
)

from emissiongate.core.telemetry import Key

HOURS_MAX = 24 * 366
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Count = Annotated[float, Field(ge=0, le=1_000_000, allow_inf_nan=False)]  # a mean of the hour
Gigabytes = Annotated[float, Field(ge=0, le=1e12, allow_inf_nan=False)]
StorageClass = Annotated[str, Field(pattern=r"^[A-Z][A-Z_]{0,63}$")]


class MetricsError(ValueError):
    """The file cannot be used."""


class Series(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    synthetic: StrictBool
    start: AwareDatetime
    interval_hours: Literal[1] = 1
    running: Annotated[list[Count], Field(max_length=HOURS_MAX)] | None = None  # instances
    cpu: Annotated[list[Share | None], Field(max_length=HOURS_MAX)] | None = None
    gpu: Annotated[list[Share | None], Field(max_length=HOURS_MAX)] | None = None
    requests: Annotated[list[Annotated[int, Field(ge=0)]], Field(max_length=HOURS_MAX)] | None = (
        None
    )
    # What only the store itself knows, for the sweep:
    stored_gb: Annotated[dict[StorageClass, Gigabytes], Field(max_length=20)] | None = None
    unattached_days: Annotated[int, Field(ge=0, le=36_500)] | None = None
    as_of: AwareDatetime | None = None  # when these two were read
    resource_id: str | None = None  # whose it is; the name of the file says it too
    project: str | None = None

    @model_validator(mode="after")
    def _one_value_an_hour(self) -> Series:
        if not 2000 <= self.start.year <= 2100:
            raise ValueError("start is not a time of a measurement")
        stored = self.stored_gb is not None or self.unattached_days is not None
        if stored and self.as_of is None:
            raise ValueError("stored_gb and unattached_days need as_of, the time they were read")
        if (self.running is None) != (self.cpu is None):
            raise ValueError("running and cpu belong together")
        if self.running is None or self.cpu is None:
            return self
        n = len(self.running)
        if any(x is not None and len(x) != n for x in (self.cpu, self.gpu, self.requests)):
            raise ValueError("the series have different lengths")
        for i, (count, cpu) in enumerate(zip(self.running, self.cpu, strict=True)):
            if count and cpu is not None and self.gpu is not None and self.gpu[i] is None:
                raise ValueError(f"no gpu value for hour {i}, which has a cpu value")
        return self


def end(series: dict) -> datetime:
    """When the oldest of what it says was measured."""
    ends = [series["start"] + timedelta(hours=len(series["cpu"]))] if series["cpu"] else []
    ends += [series["as_of"]] if series["as_of"] is not None else []
    return min(ends, default=series["start"])


def too_old(series: dict, now: datetime, days: int) -> bool:
    """Whether what it measured ends before the look-back period. The demo's clock is made up."""
    measured = series["cpu"] is not None or series["as_of"] is not None
    return measured and end(series) < now - timedelta(days=days) and not series["synthetic"]


def _series(doc: object, name: str) -> Series:
    try:
        return Series.model_validate(doc)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x)[:40] for x in first["loc"]) or "file"
        raise MetricsError(f"{name}: {where}: {first['msg'][:200]}") from exc


def checked(doc: dict, name: str) -> dict:
    """The same, if it is what `load` takes."""
    _series(doc, name)
    return doc


def find(metrics_dir: Path, keys: Sequence[Key]) -> tuple[Key | None, dict | None]:
    """The first of these files that is there, and what it says."""
    for key in keys:
        if (series := load(metrics_dir, key.file, key)) is not None:
            return key, series
    return None, None


def load(metrics_dir: Path, name: str, key: Key | None = None) -> dict | None:
    """The file of this name. One that is named by an address has to say it is of that: some systems
    do not tell `Web` from `web`."""
    path = metrics_dir / f"{name}.json"
    if not path.exists():
        return None
    try:
        series = _series(json.loads(path.read_text(encoding="utf-8")), path.name)
    except MetricsError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise MetricsError(f"{path.name}: {str(exc)[:200]}") from exc
    if key is not None and key.address:
        whose = (series.resource_id, series.project or "")
        if whose != (key.address, key.project):
            raise MetricsError(f"{path.name[:120]}: it does not say it is of this resource")
    elif series.resource_id not in (None, name):
        raise MetricsError(f"{path.name}: it says it is of another resource")
    return series.model_dump()
