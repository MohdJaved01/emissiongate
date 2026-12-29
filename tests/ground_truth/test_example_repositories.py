"""The example repositories show what their pages say (ADR-0064).

`plan-json` needs a module from the registry, so only its published repository shows it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from emissiongate.cli import app
from emissiongate.orchestrator import local
from emissiongate.tools.tf import TofuConfig

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.tofu, pytest.mark.slow]


@pytest.mark.parametrize(
    ("name", "status", "net", "suggests"),
    [
        # one m5.large in eu-west-1, half busy, is 14.3 kgCO2e a year (docs/POLICY_COOKBOOK.md)
        ("minimal", "pass_with_warning", 4 * 14.3, {"schedule", "graviton"}),
        ("forks", "pass", 14.3, None),
        ("monorepo", "ack_required", 5 * 14.3, None),  # an m5.xlarge is two m5.large
    ],
)
def test_the_gate_on_an_example(
    name: str,
    status: str,
    net: float,
    suggests: set[str] | None,
    tmp_path: Path,
    tofu_cfg: TofuConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = ROOT / "scripts" / "build_example_repos.py"
    subprocess.run([sys.executable, script, tmp_path / "out"], check=True)
    repo = tmp_path / "out" / name

    def git(*args: str) -> None:
        who = ("-c", "user.email=test@example.invalid", "-c", "user.name=example")
        subprocess.run(["git", "-C", repo, *who, *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "example")
    git("checkout", "-q", "-b", "change")
    # with a new time: the size can be the same, and git would see no change
    change = tmp_path / "out" / f"{name}.pull-request"
    shutil.copytree(change, repo, dirs_exist_ok=True, copy_function=shutil.copy)
    git("commit", "-q", "-a", "-m", "change")

    monkeypatch.setattr(local, "folder", lambda: tmp_path / "home")
    monkeypatch.setenv("EG_TOFU_PLUGIN_DIR", str(tofu_cfg.plugin_dir))
    r = CliRunner().invoke(app, ["gate", "--local", "--estate-dir", str(repo)])
    assert r.exit_code == 0, r.output
    (file,) = (tmp_path / "home").rglob("gate_result.json")
    result = json.loads(file.read_text(encoding="utf-8"))
    assert result["status"] == status
    assert result["net_kg_co2e_yr"] == pytest.approx(net, rel=0.01)
    if suggests is not None:
        assert {s["template"] for s in result["suggestions"]} >= suggests
