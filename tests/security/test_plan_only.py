"""tofu can only plan, only from the local mirror (invariants 3 and 10, THREAT_MODEL B3).

No tofu binary: subprocess is replaced by a recorder, so these run everywhere.
"""

from __future__ import annotations

import dataclasses
import stat
import subprocess
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.orchestrator.gate import Gate
from emissiongate.tools import tf

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Every command the module would have started."""
    out: list[dict] = []

    def record(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        out.append({"argv": argv, **kw})
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tf.subprocess, "run", record)
    monkeypatch.setattr(tf, "check_ready", lambda cfg: "tofu")
    return out


@pytest.fixture
def workspace(tmp_path: Path, spawned: list[dict]):
    estate = tmp_path / "estate"
    estate.mkdir()
    (estate / "main.tf").write_text("locals {}\n", encoding="utf-8")
    cfg = tf.TofuConfig(bin="tofu", plugin_dir=tmp_path / "mirror", sandbox=True)
    with tf.Workspace(cfg, estate) as ws:
        yield ws


@pytest.mark.parametrize(
    "args",
    [
        ("apply", "-auto-approve"),
        ("destroy",),
        ("import", "aws_instance.x", "i-1"),
        ("state", "rm", "aws_instance.x"),
        ("console",),
        ("login",),
        ("force-unlock", "1"),
        ("taint", "aws_instance.x"),
        ("workspace", "new", "x"),
        ("-chdir=/", "apply"),
        ("PLAN",),
        (),
    ],
)
def test_only_plan_subcommands_can_start(workspace, spawned: list[dict], args) -> None:
    with pytest.raises(tf.TofuError):
        workspace.run(*args)
    assert spawned == []  # refused before a process exists


def test_the_subcommand_allowlist_is_exactly_the_reviewed_one() -> None:
    assert {"init", "fmt", "validate", "plan", "show", "version"} == tf.ALLOWED_SUBCOMMANDS


def test_plans_use_the_local_mirror_and_never_refresh(
    workspace, spawned: list[dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    workspace.plan_json()
    init, plan, show = (c["argv"][1:] for c in spawned)
    assert init[0] == "init" and "-backend=false" in init
    assert f"-plugin-dir={tmp_path / 'mirror'}" in init
    assert plan[0] == "plan" and "-refresh=false" in plan
    assert show[0] == "show"
    for call in spawned:
        assert call["argv"][0] == "tofu"
        assert "GITHUB_TOKEN" not in call["env"] and not call.get("shell")


def test_a_sandbox_workspace_has_read_only_inputs(workspace) -> None:
    workspace.add_file("generated.tf", "locals {}\n")
    for name in ("main.tf", "generated.tf"):
        assert not (workspace.dir / name).stat().st_mode & stat.S_IWUSR, name


def test_the_gate_plans_in_sandbox_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Stop(Exception):
        pass

    seen: list[tf.TofuConfig] = []

    def workspace(cfg: tf.TofuConfig, *_: object) -> None:
        seen.append(cfg)
        raise Stop

    monkeypatch.setattr(tf, "Workspace", workspace)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", "-q", str(repo)], check=True, capture_output=True)
    for text in ("locals {}\n", "locals {\n  a = 1\n}\n"):  # only a change is planned
        (repo / "main.tf").write_text(text, encoding="utf-8")
        for args in (
            ("add", "-A"),
            ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c"),
        ):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    settings = dataclasses.replace(load_settings(ROOT, ci=True), runs_dir=tmp_path / "runs")
    with pytest.raises(Stop):
        Gate(settings, repo, "main~1", "main").run()
    (cfg,) = seen
    assert cfg.sandbox
    assert cfg.data_dir is not None and not cfg.data_dir.is_relative_to(repo)
