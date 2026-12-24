"""Which instance types a change may propose (INTERVENTIONS, ADR-0036). Pure functions.

The factors file knows every type CCF knows. Knowing a type's energy is not a reason to propose it,
so the sweep and the gate both ask here.
"""

from __future__ import annotations

import re

from emissiongate.core.factors import Factors, InstanceSpec

# Graviton3 and T4g: one family for each class. CCF gives Graviton2, 3 and 4 the same watts, so a
# newer family has no figure in its favour, and it is in fewer regions.
GRAVITON_FAMILY = {"m": "m7g", "c": "c7g", "r": "r7g", "t": "t4g"}
# General families only: no local disks (d), no extra network (n), no special memory (b, z).
_X86_GENERAL = re.compile(r"(?P<cls>[mcrt])\d[ai]?(?:-flex)?")
# Families where a smaller size is the same machine with less CPU, memory and bandwidth. The others
# also lose local disks (i, d, h, g, every d in a name), or were chosen for one special property.
_SAME_BUT_SMALLER = re.compile(r"(?:db\.)?[mcr](?:[4-9]|\d\d)[abgin]*(?:-flex)?")
# CPU load is measured, memory use is not, and memory shrinks with the size.
MAX_VCPU_RATIO = 4


def graviton_equivalent(factors: Factors, spec: InstanceSpec) -> str | None:
    """The arm64 type of the same class and size, or None."""
    m = _X86_GENERAL.fullmatch(spec.family)
    if m is None or spec.arch != "x86_64" or spec.gpu_count:
        return None
    target = f"{GRAVITON_FAMILY[m['cls']]}.{spec.size}"
    if not factors.has_instance(target):
        return None
    same = factors.instance(target).value
    return target if (same.vcpu, same.memory_gib) == (spec.vcpu, spec.memory_gib) else None


def smaller_sizes(factors: Factors, spec: InstanceSpec) -> list[InstanceSpec]:
    """Smaller sizes of the same family, smallest first. None for bare metal, which no virtual size
    replaces, and none for burstable types, whose load is limited by CPU credits."""
    if not _SAME_BUT_SMALLER.fullmatch(spec.family) or "metal" in spec.size:
        return []
    found = []
    for name in factors.instance_types():
        if name.rsplit(".", 1)[0] != spec.family or "metal" in name:
            continue
        s = factors.instance(name).value
        same_gpu = s.gpu == spec.gpu and s.gpu_count == spec.gpu_count
        if same_gpu and s.arch == spec.arch and s.vcpu < spec.vcpu <= MAX_VCPU_RATIO * s.vcpu:
            found.append(s)
    return sorted(found, key=lambda s: (s.vcpu, s.instance_type))
