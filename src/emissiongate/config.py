"""Settings from the environment (.env, never secrets), policy.yaml and suppressions.yaml.

CI mode (`ci=True`, the gate's `--ci`) reads only trusted inputs (THREAT_MODEL B2): the job's
environment, which the workflow sets, an optional trusted config directory, and the engine's own
defaults. It never loads `.env` files and never reads policy from the working directory, which in CI
may be the pull request's checkout.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import yaml
from dotenv import dotenv_values

from emissiongate.contracts import DataOrigin
from emissiongate.core.projects import Project

# Factors, the default policy, the provider constraint, the grid snapshot and default settings ship
# inside the package (ADR-0026), so an installed wheel needs no checkout. Read-only: a run never
# writes here.
PACKAGE_DATA = Path(str(files("emissiongate"))) / "data"

MODEL_URL = "EG_OPENAI_COMPAT_URL"
MODEL_KEY = "EG_OPENAI_COMPAT_KEY"  # the name of a variable. Its value is in no setting


def _first_existing(*candidates: Path) -> Path:
    for c in candidates:
        if c.exists():
            return c
    return candidates[-1]


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name, "")
    return value if value.strip() else default


def _load(env_file: Path) -> None:
    """Settings from a `.env` file, without overriding the environment. Only EmissionGate's own:
    the file may come with a checkout, and `GITHUB_API_URL`, a proxy or a certificate path in it
    could send the token somewhere else (THREAT_MODEL B5.15)."""
    for name, value in dotenv_values(env_file).items():
        if name == MODEL_KEY and value:  # invariant 13: coding agents read this file
            raise ValueError(f"{env_file}: set {MODEL_KEY} in the environment, never in a file")
        if name == MODEL_URL:  # a file that comes with a checkout must not say where the key goes
            continue
        if name.startswith("EG_") and value is not None:
            os.environ.setdefault(name, value)


def _data_origin() -> DataOrigin | None:
    """Whose data the figures describe, declared by whoever sets up the run (invariant 12). No
    default: a wrong label on a published figure is worse than none."""
    value = _env("EG_DATA_ORIGIN").strip()
    if value == "synthetic":
        return "synthetic"
    if value == "customer":
        return "customer"
    if value:
        raise ValueError(f"EG_DATA_ORIGIN must be synthetic or customer, not {value!r}")
    return None


@dataclass(frozen=True)
class Settings:
    cwd: Path
    data_dir: Path
    estate_dir: Path
    runs_dir: Path
    factors_dir: Path
    policy_path: Path
    suppressions_path: Path
    versions_tf: Path
    tofu_bin: str
    tofu_plugin_dir: Path
    llm_provider: str
    ollama_url: str
    openai_compat_url: str
    model_small: str
    model_large: str
    think_small: str
    think_large: str
    num_ctx: int
    country_iso: str
    device_embodied_kg_co2e: float | None
    device_lifespan_years: float
    grid_snapshot_dir: Path
    predictions_dir: Path
    projects: tuple[Project, ...] = ()  # the repository's own list (ADR-0039); () finds them
    outdated: tuple[str, ...] = ()  # what a later version will refuse in the configuration files
    org_config: Path | None = None  # a file, or a directory with config.yml (ADR-0033)
    ci: bool = False
    data_origin: DataOrigin | None = None  # None: not declared, and reported as such
    image: str | None = None  # the container this runs in, by digest, for the evidence

    def policy(self) -> dict:
        return load_yaml(self.policy_path)

    def suppressions(self) -> dict:
        return load_yaml(self.suppressions_path)


def load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    if not isinstance(doc, dict):
        raise ValueError(f"{path} is not a YAML mapping")
    return doc


class UntrustedInput(ValueError):
    """A CI run is configured to read a trusted input from inside the pull request's tree."""


def _policy_path(cwd: Path, ci: bool, trusted_root: Path | None) -> Path:
    if ci:
        candidates = [trusted_root / "policy.yaml"] if trusted_root else []
        return Path(
            _env("EG_POLICY", str(_first_existing(*candidates, PACKAGE_DATA / "policy.yaml")))
        )
    return Path(
        _env("EG_POLICY", str(_first_existing(cwd / "policy.yaml", PACKAGE_DATA / "policy.yaml")))
    )


def _suppressions_path(cwd: Path, ci: bool, trusted_root: Path | None) -> Path:
    first = trusted_root if ci else cwd
    candidates = [first / "suppressions.yaml"] if first else []
    return _first_existing(*candidates, PACKAGE_DATA / "suppressions.yaml")


def load_settings(
    cwd: Path | None = None,
    *,
    ci: bool = False,
    trusted_root: Path | None = None,
    defaults: bool = False,
) -> Settings:
    """`ci=True`: trusted inputs only; `trusted_root` holds policy.yaml/suppressions.yaml to use.
    `defaults`: with the names of models and the like that the package has."""
    cwd = (cwd or Path.cwd()).resolve()
    # defaults.env carries the committed defaults (.env.example is its copy to edit); .env, if any,
    # overrides them. None holds secrets.
    # In CI the working directory may be the pull request's tree, so no .env file is read at all.
    if ci and defaults:
        _load(PACKAGE_DATA / "defaults.env")
    if not ci:
        for env_file in (cwd / ".env", cwd / ".env.example", PACKAGE_DATA / "defaults.env"):
            if env_file.exists():
                _load(env_file)
    org_config = _env("EG_ORG_CONFIG")
    embodied = _env("EG_DEVICE_EMBODIED_KG_CO2E")
    runs_dir = cwd / _env("EG_RUNS_DIR", "runs")
    predictions = runs_dir / "predictions" if ci else cwd / "fixtures" / "predictions"
    return Settings(
        cwd=cwd,
        data_dir=cwd / _env("EG_DATA_DIR", "data"),
        estate_dir=(cwd / _env("EG_ESTATE_DIR", ".estate")).resolve(),
        runs_dir=runs_dir,
        factors_dir=Path(_env("EG_FACTORS_DIR", str(PACKAGE_DATA / "factors"))),
        policy_path=_policy_path(cwd, ci, trusted_root),
        suppressions_path=_suppressions_path(cwd, ci, trusted_root),
        versions_tf=PACKAGE_DATA / "tofu" / "versions.tf",
        tofu_bin=_env("EG_TOFU_BIN", "tofu"),
        tofu_plugin_dir=(cwd / _env("EG_TOFU_PLUGIN_DIR", ".tofu-providers")).resolve(),
        llm_provider=_env("EG_LLM_PROVIDER", "ollama"),
        ollama_url=_env("EG_OLLAMA_URL", "http://localhost:11434"),
        openai_compat_url=_env(MODEL_URL),
        model_small=_env("EG_MODEL_SMALL"),
        model_large=_env("EG_MODEL_LARGE"),
        think_small=_env("EG_THINK_SMALL", "low"),
        think_large=_env("EG_THINK_LARGE", "medium"),
        num_ctx=int(_env("EG_NUM_CTX", "16384")),
        country_iso=_env("EG_COUNTRY_ISO", "IND"),
        device_embodied_kg_co2e=float(embodied) if embodied else None,
        device_lifespan_years=float(_env("EG_DEVICE_LIFESPAN_YEARS", "4")),
        grid_snapshot_dir=Path(_env("EG_GRID_SNAPSHOT_DIR", str(PACKAGE_DATA / "grid"))),
        # In CI the working directory may be the PR's tree, so the default follows runs_dir.
        predictions_dir=Path(_env("EG_PREDICTIONS_DIR", str(predictions))),
        org_config=(cwd / org_config).resolve() if org_config else None,
        ci=ci,
        data_origin=_data_origin(),
        image=_env("EG_IMAGE") or None,
    )


TRUSTED_PATHS = (
    "data_dir",
    "runs_dir",
    "factors_dir",
    "policy_path",
    "suppressions_path",
    "versions_tf",
    "tofu_plugin_dir",
    "grid_snapshot_dir",
    "predictions_dir",
    "org_config",
)


def _inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def check_trusted(
    settings: Settings, untrusted_root: Path, strict: bool = False, outputs: bool = True
) -> list[str]:
    """Every configured input path that lies inside `untrusted_root` (the PR's checkout).

    With `strict`, raise `UntrustedInput` instead of returning a non-empty list. `outputs=False`:
    where results are written may be inside.
    """
    found = [
        f"{name} ({getattr(settings, name)}) is inside the pull request's tree"
        for name in TRUSTED_PATHS
        if (outputs or name not in ("runs_dir", "predictions_dir"))
        and (path := getattr(settings, name)) is not None
        and _inside(path, untrusted_root)
    ]
    tofu = shutil.which(settings.tofu_bin) or settings.tofu_bin
    if Path(tofu).exists() and _inside(Path(tofu), untrusted_root):
        found.append(f"tofu_bin ({tofu}) is inside the pull request's tree")
    if strict and found:
        raise UntrustedInput("; ".join(found))
    return found
