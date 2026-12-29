"""Which model the runtime uses, from a bake-off: the rule of ADR-0013."""

from __future__ import annotations

from emissiongate.contracts import BakeoffRow

MIN_VALID_FIRST_TRY = 0.95
MIN_AGREEMENT = 0.90


def qualifies(row: BakeoffRow) -> bool:
    return (
        row.cases > 0
        and row.schema_valid_first_try >= MIN_VALID_FIRST_TRY
        and row.decision_agreement >= MIN_AGREEMENT
    )


def _name(row: BakeoffRow) -> str:
    return f"{row.model} (think {row.think})"


def choose(rows: list[BakeoffRow]) -> tuple[BakeoffRow | None, str]:
    """The model with the lowest energy per case among those that are good enough, and why."""
    good = [r for r in rows if qualifies(r)]
    if not good:
        return None, "No model qualifies, so offline behaviour stays the default."
    known = [(r.energy_kwh / r.cases, _name(r), r) for r in good if r.energy_kwh is not None]
    if len(known) < len(good):
        unknown = ", ".join(sorted(_name(r) for r in good if r.energy_kwh is None))
        return None, f"The energy of {unknown} is not known, so the rule cannot choose."
    best = min(known, key=lambda k: k[:2])[2]
    if len(good) == 1:
        return best, f"{_name(best)} is the only model that qualifies."
    return (
        best,
        f"{_name(best)} qualifies, and used the least energy per case ({best.energy_label}).",
    )
