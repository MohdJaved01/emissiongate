"""Which metrics to ask for: a plan -> the resources, and what AWS calls each of them (ADR-0069)."""

from __future__ import annotations

from emissiongate.agents import collector, diff_collector
from emissiongate.core import planjson, telemetry
from emissiongate.core.factors import Factors


def wanted(
    side: planjson.Side, factors: Factors
) -> tuple[list[telemetry.Wanted], list[tuple[str, str]]]:
    """What runs and can be asked for, and (address, reason) for the rest: in the rows of the sweep
    and the gate, so each answer gets the file that they look for."""
    values = {i.address: i.values for i in side.instances}
    out: list[telemetry.Wanted] = []
    left: list[tuple[str, str]] = []
    for found in collector.found_in(side):
        u = found.unit
        what = telemetry.LOADS.get(u.tf_type)
        attribute = "bucket" if u.tf_type == telemetry.BUCKET else what[2] if what else None
        if u.tf_type in diff_collector.STORAGE_TYPES:
            continue  # its size is in the plan
        if attribute is None:
            left.append((u.address, "there are no queries for this kind of resource yet"))
            continue
        if not u.region:
            left.append((u.address, "the plan does not say its region"))
            continue
        if telemetry.file_name(u.address) is None:
            left.append((u.address, "its address is too long for the name of a file"))
            continue
        ids = [values[i.address].get(attribute) for i in u.instances or (u,)]
        if not all(isinstance(x, str) and x for x in ids):
            left.append(
                (u.address, f"the plan does not say its {attribute}: is it from real state?")
            )
            continue
        kind = u.instance_type
        gpu = bool(kind and factors.has_instance(kind) and factors.instance(kind).value.gpu_count)
        out.append(telemetry.Wanted(u.address, u.tf_type, u.region, tuple(ids), gpu))
    return out, left


__all__ = ["wanted"]
