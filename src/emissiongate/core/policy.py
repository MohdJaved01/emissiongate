"""Guardrails from policy.yaml and suppressions.yaml (AGENTS.md invariant 6). Fail closed.

Order: suppressions, protected tags (refuse), missing required tags (protect), restrictions
(allow-list), advisory-only kinds. Unknown or malformed policy input raises `PolicyError`; it never
means "allowed".
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date

from pydantic import ValidationError

from emissiongate.contracts import Intervention, Resource
from emissiongate.core.policyfile import PolicyFile, Suppression, SuppressionsFile, told

ALL_INTERVENTIONS: tuple[Intervention, ...] = (
    "rightsize",
    "schedule",
    "graviton",
    "storage_tier",
    "time_shift",
)


class PolicyError(ValueError):
    """policy.yaml or suppressions.yaml is missing a key or has an unknown value."""


@dataclass(frozen=True)
class Verdict:
    resource_id: str
    allowed: tuple[Intervention, ...]
    blocked_by: tuple[str, ...] = ()
    forbid: tuple[str, ...] = ()
    suppressed_by: tuple[str, ...] = ()

    @property
    def refused(self) -> bool:
        return not self.allowed


@dataclass(frozen=True)
class Policy:
    raw: dict
    suppressions: tuple[Suppression, ...] = field(default_factory=tuple)

    @classmethod
    def from_docs(cls, policy: dict, suppressions: dict | None) -> Policy:
        if not isinstance(policy, dict):
            raise PolicyError("policy must be a mapping")
        try:
            PolicyFile.model_validate(policy)
        except ValidationError as exc:
            raise PolicyError(f"policy.yaml: {told(exc)}") from None
        try:
            entries = SuppressionsFile.model_validate(suppressions).suppressions
        except ValidationError as exc:
            raise PolicyError(f"suppressions.yaml: {told(exc)}") from None
        return cls(policy, tuple(entries))

    @property
    def thresholds(self) -> dict:
        return self.raw["thresholds"]

    @property
    def ceilings(self) -> dict:
        return self.raw["ceilings"]

    @property
    def gate(self) -> dict:
        if "gate" not in self.raw:
            raise PolicyError("policy.yaml has no 'gate' section")
        return self.raw["gate"]

    @property
    def advisory_only(self) -> tuple[str, ...]:
        return tuple(self.raw["advisory_only"])

    def schedule_allowed(self, tags: dict[str, str]) -> bool:
        if tags.get("ScheduleOk", "").lower() == "true":
            return True
        return tags.get("Environment") in self.raw["schedule_allowed_environments"]

    def _named(self, resource: Resource) -> list[Suppression]:
        """An entry names a resource by its id or by its address in the code."""
        names = (resource.resource_id, resource.tf_address)
        return [e for e in self.suppressions if e.resource_id in names]

    def _suppressed(self, resource: Resource, today: date) -> list[tuple[str, str]]:
        return [
            (e.intervention, e.label or "suppressed")
            for e in self._named(resource)
            if e.until >= today
        ]

    def suppressed(self, names: Collection[str], intervention: str, today: date) -> str | None:
        """The label of an entry that holds today for a fix of one of these names, or None."""
        for e in self.suppressions:
            wanted = e.intervention in ("*", intervention)
            if wanted and e.resource_id in names and e.until >= today:
                return e.label or "suppressed"
        return None

    def expired(self, today: date, resource: Resource | None = None) -> list[Suppression]:
        """Entries that no longer apply: all of them, or those of one resource."""
        entries = self.suppressions if resource is None else self._named(resource)
        return [e for e in entries if e.until < today]

    def evaluate(
        self, resource: Resource, today: date, unknown_tags: Collection[str] = ()
    ) -> Verdict:
        """`unknown_tags`: tags that have a value nobody can read yet ("*": there may be any). One
        that a rule needs refuses the resource, like a missing one."""
        tags = resource.tags
        refusals: list[str] = []
        restrictions: list[str] = []
        forbid: list[str] = []
        allowed: list[Intervention] = list(ALL_INTERVENTIONS)

        ruled = {r["key"] for r in self.raw["protected_tags"]} | set(self.raw["required_tags"])
        unclear = sorted(ruled if "*" in unknown_tags else ruled & set(unknown_tags))
        refusals += [f"unknown-tag:{key}" for key in unclear]

        for rule in self.raw["protected_tags"]:
            value = tags.get(rule["key"])
            if value is None or value not in rule["values"]:
                continue
            label = f"tag:{rule['key']}={value}"
            if rule["action"] == "refuse":
                refusals.append(label)
            else:  # restrict
                allow = rule.get("allow_interventions")
                if not isinstance(allow, list):
                    raise PolicyError(f"restrict rule for {label} needs allow_interventions")
                allowed = [i for i in allowed if i in allow]
                forbid.extend(rule.get("forbid", []))
                restrictions.append(f"{label} (restricted to {', '.join(allow)})")

        for key in self.raw["required_tags"]:
            if not tags.get(key) and key not in unclear:
                refusals.append(f"missing-tag:{key}")

        if refusals:
            allowed = []
        blocked = refusals + restrictions

        suppressed = self._suppressed(resource, today)
        suppressed_by = []
        for intervention, label in suppressed:
            allowed = [] if intervention == "*" else [i for i in allowed if i != intervention]
            suppressed_by.append(f"{label}:{intervention}")

        return Verdict(
            resource_id=resource.resource_id,
            allowed=tuple(allowed),
            blocked_by=tuple(blocked),
            forbid=tuple(forbid),
            suppressed_by=tuple(suppressed_by),
        )
