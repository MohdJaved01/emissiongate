"""The installed package needs no checkout (ENTERPRISE_READINESS E2, ADR-0026).

These are the fast checks. `scripts/check_wheel.sh` proves the rest in CI: it installs the built
wheel in a clean environment and runs the gate and the offline demo from an empty directory.
"""

from __future__ import annotations

import ast
import dataclasses
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.config import PACKAGE_DATA, load_settings

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "emissiongate"
WRITTEN = {"cwd", "data_dir", "runs_dir", "estate_dir", "tofu_plugin_dir", "predictions_dir"}


def test_every_non_python_file_is_declared_as_package_data() -> None:
    """A file the wheel leaves out works in an editable install and fails for everyone else."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = config["tool"]["setuptools"]["package-data"]["emissiongate"]
    shipped = {p for pattern in patterns for p in PACKAGE.glob(pattern) if p.is_file()}
    present = {
        p
        for p in PACKAGE.rglob("*")
        if p.is_file() and p.suffix not in (".py", ".pyc") and p.name != "AGENTS.md"
    }
    assert present == shipped
    assert {"policy.yaml", "versions.tf", "defaults.env"} <= {p.name for p in shipped}


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.stem)
def test_no_module_reaches_outside_the_package(path: Path) -> None:
    """`Path(__file__).parents[n]` above the package is the repository in a checkout, and
    site-packages once installed."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and "__file__" in ast.unparse(node.value)
        ):
            level = ast.literal_eval(node.slice)
            assert path.parents[level].is_relative_to(PACKAGE), f"{path.name}: parents[{level}]"


@pytest.mark.parametrize("ci", [True, False])
def test_default_inputs_ship_and_outputs_stay_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ci: bool
) -> None:
    for name in ("EG_POLICY", "EG_FACTORS_DIR", "EG_GRID_SNAPSHOT_DIR", "EG_PREDICTIONS_DIR"):
        monkeypatch.delenv(name, raising=False)
    s = load_settings(tmp_path, ci=ci)
    paths = {f.name: getattr(s, f.name) for f in dataclasses.fields(s) if "Path" in str(f.type)}
    assert paths.pop("org_config") is None  # only if the job names one
    for name, path in paths.items():
        if name in WRITTEN:  # never inside the installed package
            assert path.is_relative_to(tmp_path.resolve()), name
        else:
            assert path.is_relative_to(PACKAGE_DATA) and path.exists(), name


def test_packaged_defaults_match_the_example_people_copy() -> None:
    assert (PACKAGE_DATA / "defaults.env").read_bytes() == (ROOT / ".env.example").read_bytes()


def test_versions_tf_prints_the_packaged_constraint() -> None:
    result = CliRunner().invoke(app, ["versions-tf"])
    assert result.exit_code == 0
    assert result.stdout == (PACKAGE_DATA / "tofu" / "versions.tf").read_text(encoding="utf-8")
