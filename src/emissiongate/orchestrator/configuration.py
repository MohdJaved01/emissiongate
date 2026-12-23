"""The configuration a run uses, read from trusted places only (ADR-0033, THREAT_MODEL B2).

The package's defaults, changed by the organisation's file (`EG_ORG_CONFIG`, put there by the
workflow), changed by the repository's own `.emissiongate/config.yml` at a trusted commit: the pull
request's base when evaluating, the default branch when publishing. Every read is ledgered.
"""

from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

import yaml

from emissiongate.config import Settings, load_yaml
from emissiongate.core import consumer
from emissiongate.core.consumer import ConfigError, ConsumerConfig
from emissiongate.core.factors import FACTORS_FILE, Factors
from emissiongate.core.ledger import Ledger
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


def trusted_settings(
    s: Settings, repo: Path | None, ref: str, tmp: Path, ledger: Ledger, state: str
) -> tuple[Settings, dict[str, str]]:
    """Settings with the policy and suppressions in force, and where they came from.

    With `repo`, reads commit `ref` of it. `.emissiongate/config.yml` changes the defaults;
    `policy.yaml` and `suppressions.yaml` replace them whole, and cannot be mixed with either
    configuration file. Raises `ConfigError` for anything unusable: never a silent default.
    """
    sources = {"policy": str(s.policy_path), "suppressions": str(s.suppressions_path)}
    configs: list[ConsumerConfig] = []
    names: list[str] = []
    if s.org_config is not None:
        config, digest = organisation(s.org_config)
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
    for key, name in WHOLE.items():
        if name in blobs:
            (trusted / name).write_bytes(blobs[name])
            paths[f"{key}_path"] = trusted / name
            sources[key] = f"commit:{sha}:{FOLDER}/{name}"
    if consumer.NAMES[0] in blobs:
        where = f"{FOLDER}/{consumer.NAMES[0]}"
        try:
            configs.append(consumer.parse(blobs[consumer.NAMES[0]]))
        except ConfigError as exc:
            raise ConfigError(f"{where}: {exc}") from None
        names.append(f"commit:{sha}:{where}")
    if configs:
        for (key, name), doc in zip(WHOLE.items(), effective(s, configs), strict=True):
            (trusted / name).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
            paths[f"{key}_path"] = trusted / name
            sources[key] = " + ".join([sources[key], *names])
    return dataclasses.replace(s, **paths), sources
