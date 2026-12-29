"""Prices the gate may show beside the carbon (METHODOLOGY §3b, ADR-0043). Pure.

They come from a file that the customer makes: from AWS's public price list, or from their own
billing export (`emissiongate prices`). The demo's synthetic table is read too. A price that is
not in the file is unknown: never zero, and never one from another region. Cost decides nothing.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from emissiongate.contracts import Frozen, PriceSource

FILE = "prices.json"
SYNTHETIC_FILE = "prices_synthetic.json"
ANY_REGION = "*"  # the synthetic table has one price for every region
Price = Annotated[float, Field(gt=0, lt=100_000)]
_NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}|[A-Z][A-Z_]{0,63}|\*")


class PriceError(ValueError):
    """The file cannot be used."""


class Prices(Frozen):
    schema_version: Literal[1] = 1
    source: PriceSource
    as_of: str = Field(default="", pattern=r"^([0-9]{4}-[0-9]{2}-[0-9]{2})?$")
    currency: Literal["USD"] = "USD"
    instance_usd_per_hour: dict[str, dict[str, Price]] = Field(default_factory=dict)
    storage_usd_per_gb_month: dict[str, dict[str, Price]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _names(self) -> Prices:
        for table in (self.instance_usd_per_hour, self.storage_usd_per_gb_month):
            for region, prices in table.items():
                if bad := [n for n in (region, *prices) if not _NAME.fullmatch(n)]:
                    raise ValueError(f"not a region or type: {bad[0][:80]!r}")
        return self

    def hour(self, region: str, instance_type: str) -> float | None:
        return self._find(self.instance_usd_per_hour, region, instance_type)

    def gb_month(self, region: str, volume_type: str) -> float | None:
        return self._find(self.storage_usd_per_gb_month, region, volume_type)

    def may_offer(self, region: str, instance_type: str) -> bool:
        """False if the list has the region's types, and not this one. A bill has only the types
        that are used, and AWS's list is of EC2 only, so they say nothing of the others."""
        if self.source == "billing":
            return True
        if self.source == "aws-price-list" and (
            region not in self.instance_usd_per_hour or instance_type.startswith("db.")
        ):
            return True
        return self.hour(region, instance_type) is not None

    def of(self, types: set[tuple[str, str]], volumes: set[tuple[str, str]]) -> Prices:
        """Only the prices of these (region, name) pairs, for the record of a run."""
        tables: list[dict[str, dict[str, float]]] = [{}, {}]
        for table, names, find in (
            (tables[0], types, self.hour),
            (tables[1], volumes, self.gb_month),
        ):
            for region, name in sorted(names):
                # Without a region that has a name there is no figure, and so no price was used.
                if _NAME.fullmatch(region) and (price := find(region, name)) is not None:
                    table.setdefault(region, {})[name] = price
        return self.model_copy(
            update={"instance_usd_per_hour": tables[0], "storage_usd_per_gb_month": tables[1]}
        )

    @staticmethod
    def _find(table: dict[str, dict[str, float]], region: str, name: str) -> float | None:
        for where in (region, ANY_REGION):
            if name in table.get(where, {}):
                return table[where][name]
        return None


def synthetic(per_hour: dict[str, float], per_gb_month: dict[str, float] | None = None) -> Prices:
    return Prices(
        source="synthetic",
        instance_usd_per_hour={ANY_REGION: per_hour},
        storage_usd_per_gb_month={ANY_REGION: per_gb_month or {}},
    )


def parse(doc: object, is_synthetic: bool = False) -> Prices:
    try:
        if not is_synthetic:
            prices = Prices.model_validate(doc)
            if prices.source == "synthetic":
                raise PriceError(f"synthetic prices belong in {SYNTHETIC_FILE}")
            return prices
        if not isinstance(doc, dict) or doc.get("synthetic") is not True:
            raise PriceError("the demo's price file must say that it is synthetic")
        return synthetic(
            doc.get("instance_usd_per_hour_synthetic", {}),
            doc.get("storage_usd_per_gb_month_synthetic", {}),
        )
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(x)[:60] for x in first["loc"])
        raise PriceError(f"{where or 'file'}: {first['msg'][:200]}") from exc
