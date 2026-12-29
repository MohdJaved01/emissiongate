"""Utilisation series: `metrics/<resource_id>.json`, one value for each hour (GATE §3).

The gate and the sweep read the customer's own series, or the demo's. Every file says which it is.
Nothing in a file is guessed: one that does not fit is refused.
"""

from __future__ import annotations

import json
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

HOURS_MAX = 24 * 366
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Count = Annotated[int, Field(ge=0, le=1_000_000)]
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


def load(metrics_dir: Path, resource_id: str) -> dict | None:
    path = metrics_dir / f"{resource_id}.json"
    if not path.exists():
        return None
    try:
        series = Series.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x)[:40] for x in first["loc"]) or "file"
        raise MetricsError(f"{path.name}: {where}: {first['msg'][:200]}") from exc
    except (OSError, ValueError, RecursionError) as exc:
        raise MetricsError(f"{path.name}: {str(exc)[:200]}") from exc
    if series.resource_id not in (None, resource_id):
        raise MetricsError(f"{path.name}: it says it is of another resource")
    return series.model_dump()
