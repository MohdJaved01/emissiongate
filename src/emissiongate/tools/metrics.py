"""Utilisation series: `metrics/<resource_id>.json`, one value for each hour (GATE §3).

The gate reads the customer's own series, the sweep only synthetic ones until E11. Every file says
which it is. Nothing in a file is guessed: one that does not fit is refused.
"""

from __future__ import annotations

import json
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
    meta: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_value_an_hour(self) -> Series:
        if not 2000 <= self.start.year <= 2100:
            raise ValueError("start is not a time of a measurement")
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


def load(metrics_dir: Path, resource_id: str, synthetic_only: bool = True) -> dict | None:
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
    if synthetic_only and not series.synthetic:
        raise MetricsError(f"{path.name} is not labelled synthetic")
    return series.model_dump()
