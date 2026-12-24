"""The configuration a run uses, read from trusted places only (ADR-0033, THREAT_MODEL B2).

The package's defaults, changed by the organisation's file (`EG_ORG_CONFIG`, put there by the
workflow), changed by the repository's own `.emissiongate/config.yml` at a trusted commit: the pull
request's base when evaluating, the default branch when publishing. Every read is ledgered.
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
import subprocess
from pathlib import Path

import yaml

from emissiongate.config import Settings, load_yaml
from emissiongate.core import consumer
from emissiongate.core.consumer import ConfigError, ConsumerConfig
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.ledger import Ledger
from emissiongate.core.policy import Policy, PolicyError
from emissiongate.core.projects import Project
from emissiongate.core.verdict import conclusion
from emissiongate.tools import gitrefs

FOLDER = ".emissiongate"
WHOLE = {"policy": "policy.yaml", "suppressions": "suppressions.yaml"}  # each replaces the default


def organisation(path: Path) -> tuple[ConsumerConfig, str]:
    """(the organisation's defaults, SHA-256 of the file). A path that was given must be right."""
    file = path / consumer.NAMES[0] if path.is_dir() else path
    if not file.is_file():
        raise ConfigError(f"the organisation's configuration: there is no {consumer.NAMES[0]}")
    raw = file.read_bytes()
    try:
        return consumer.parse(raw), hashlib.sha256(raw).hexdigest()
    except ConfigError as exc:
        raise ConfigError(f"the organisation's configuration: {exc}") from None


def effective(s: Settings, configs: list[ConsumerConfig]) -> tuple[dict, dict]:
    cpu = Factors.load(s.factors_dir / FACTORS_FILE).constant("default_cpu_utilization").value
    return consumer.merge(load_yaml(s.policy_path), load_yaml(s.suppressions_path), configs, cpu)


UNUSABLE = (
    gitrefs.GitError,
    subprocess.TimeoutExpired,
    OSError,
    yaml.YAMLError,
    ValueError,
    OverflowError,
    RecursionError,
    LookupError,
    TypeError,
    AttributeError,
)


def trusted_settings(
    s: Settings, repo: Path | None, ref: str, tmp: Path, ledger: Ledger, state: str
) -> tuple[Settings, Policy, dict[str, str]]:
    """Settings and policy in force, and where they came from. `ConfigError` if unusable."""
    try:
        used, sources = _read(s, repo, ref, tmp, ledger, state)
        policy = Policy.from_docs(used.policy(), used.suppressions())
        _check(policy)
    except PolicyError as exc:
        raise ConfigError(str(exc)) from exc
    except UNUSABLE as exc:
        raise ConfigError(f"{type(exc).__name__}: {exc}") from exc
    return used, policy, sources


def _number(where: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ConfigError(f"{where} is not a plain, finite number")
    return float(value)


def _check(policy: Policy) -> None:
    """Every value the gate reads later, so that a whole `policy.yaml` with a gap fails here."""
    gate = policy.gate
    conclusion("not_evaluated", gate)
    for key in ("warn_kg_co2e_yr", "ack_kg_co2e_yr", "max_suggestions"):
        _number(f"gate.{key}", gate[key])
    low, high = (
        _number("gate.assumed_utilisation_band", x) for x in gate["assumed_utilisation_band"]
    )
    gpu = _number("gate.assumed_gpu_utilisation", gate["assumed_gpu_utilisation"])
    if not 0 <= low < high <= 1 or not 0 <= gpu <= 1:
        raise ConfigError("the assumed loads must be shares from 0 to 1, the lower one first")
    if not isinstance(gate["ack_label"], str) or not gate["ack_label"]:
        raise ConfigError("gate.ack_label must be text")
    if gate["max_suggestions"] < 0 or "assumed_schedule" not in gate:
        raise ConfigError("gate.max_suggestions or gate.assumed_schedule is not usable")
    for key in ("lookback_days", "rightsize_target_p95_max"):
        _number(f"thresholds.{key}", policy.thresholds[key])
    for key in ("max_wall_seconds", "max_llm_calls_per_run", "max_tokens_per_run"):
        _number(f"ceilings.{key}", policy.ceilings[key])


def unread(repo: Path, ref: str, ledger: Ledger, state: str) -> str | None:
    """What to say in a run that does not read the repository's configuration, if it has one."""
    found: list[str] = []
    try:
        sha = gitrefs.rev_parse(repo, ref)
    except gitrefs.GitError:  # a plan file, read in a checkout without that commit
        sha = ""
    for name in (*consumer.NAMES, *WHOLE.values()) if sha else ():
        try:
            if gitrefs.read_blob(repo, sha, f"{FOLDER}/{name}") is not None:
                found.append(name)
        except gitrefs.GitError:
            found.append(name)
    ledger.append(
        state=state,
        kind="tool_call",
        agent="diff_collector",
        tool="git.look_for_configuration",
        detail={"ref": ref, "sha": sha, "found": ", ".join(found)},
    )
    if not sha:
        return "the base commit is not in the checkout, so any configuration in it was not read"
    if found:
        return (
            f"the repository's configuration ({', '.join(found)}) was not read; "
            "--config-from-base reads it"
        )
    return None


def _read(
    s: Settings, repo: Path | None, ref: str, tmp: Path, ledger: Ledger, state: str
) -> tuple[Settings, dict[str, str]]:
    """Settings with the policy and suppressions in force, and where they came from.

    With `repo`, reads commit `ref` of it. `.emissiongate/config.yml` changes the defaults;
    `policy.yaml` and `suppressions.yaml` replace them whole, and cannot be mixed with either
    configuration file.
    """
    sources = {"policy": str(s.policy_path), "suppressions": str(s.suppressions_path)}
    configs: list[ConsumerConfig] = []
    names: list[str] = []
    if s.org_config is not None:
        config, digest = organisation(s.org_config)
        if config.projects:
            raise ConfigError("`projects` belongs in a repository's own configuration")
        configs.append(config)
        names.append(f"organisation:sha256:{digest}")
        ledger.append(
            state=state,
            kind="tool_call",
            agent="diff_collector",
            tool="config.read_organisation",
            detail={"sha256": digest},
        )
    blobs: dict[str, bytes] = {}
    sha = ""
    if repo is not None:
        sha = gitrefs.rev_parse(repo, ref)
        ledger.append(
            state=state,
            kind="tool_call",
            agent="diff_collector",
            tool="git.rev_parse",
            detail={"ref": ref, "sha": sha},
        )
        for name in (*consumer.NAMES, *WHOLE.values()):
            path = f"{FOLDER}/{name}"
            blob = gitrefs.read_blob(repo, sha, path)
            ledger.append(
                state=state,
                kind="tool_call",
                agent="diff_collector",
                tool="git.read_blob",
                detail={"sha": sha, "path": path, "found": blob is not None},
            )
            if blob is not None:
                blobs[name] = blob
    if consumer.NAMES[1] in blobs:
        raise ConfigError(f"{FOLDER}/{consumer.NAMES[1]} is not read; name it {consumer.NAMES[0]}")
    whole = [name for name in WHOLE.values() if name in blobs]
    if whole and (configs or consumer.NAMES[0] in blobs):
        raise ConfigError(
            f"{FOLDER}/{whole[0]} replaces every default, so it cannot be used together with "
            f"{consumer.NAMES[0]} or an organisation's configuration; move its settings to "
            f"{consumer.NAMES[0]}"
        )
    trusted = tmp / "trusted-config"
    trusted.mkdir(exist_ok=True)
    paths: dict[str, Path] = {}
    projects: tuple[Project, ...] = ()
    for key, name in WHOLE.items():
        if name in blobs:
            (trusted / name).write_bytes(blobs[name])
            paths[f"{key}_path"] = trusted / name
            sources[key] = f"commit:{sha}:{FOLDER}/{name}"
    if consumer.NAMES[0] in blobs:
        where = f"{FOLDER}/{consumer.NAMES[0]}"
        try:
            own = consumer.parse(blobs[consumer.NAMES[0]])
        except ConfigError as exc:
            raise ConfigError(f"{where}: {exc}") from None
        configs.append(own)
        projects = tuple(p.project() for p in own.projects)
        names.append(f"commit:{sha}:{where}")
    if configs:
        for (key, name), doc in zip(WHOLE.items(), effective(s, configs), strict=True):
            (trusted / name).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            paths[f"{key}_path"] = trusted / name
            sources[key] = " + ".join([sources[key], *names])
    return dataclasses.replace(s, projects=projects, **paths), sources
