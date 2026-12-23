"""E1 trusted configuration: in CI mode nothing in the pull request's tree configures the engine."""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

import pytest

from emissiongate import config
from emissiongate.config import (
    TRUSTED_PATHS,
    Settings,
    UntrustedInput,
    check_trusted,
    load_settings,
)
from emissiongate.tools import gitrefs

ROOT = Path(__file__).resolve().parents[2]
EG_VARS = (
    "EG_POLICY",
    "EG_TOFU_BIN",
    "EG_TOFU_PLUGIN_DIR",
    "EG_DATA_DIR",
    "EG_RUNS_DIR",
    "EG_FACTORS_DIR",
    "EG_GRID_SNAPSHOT_DIR",
    "EG_PREDICTIONS_DIR",
    "EG_ESTATE_DIR",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # load_dotenv writes into os.environ. setenv records the original value so teardown restores
    # it (or removes the variable), even when a test's load_settings() added it.
    for name in EG_VARS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _hostile_tree(tmp: Path) -> Path:
    """A pull request's working tree that tries to configure the engine."""
    tree = tmp / "pr"
    tree.mkdir()
    (tree / ".env").write_text(
        "EG_TOFU_BIN=./evil.sh\nEG_POLICY=./lax.yaml\nEG_TOFU_PLUGIN_DIR=./mirror\n",
        encoding="utf-8",
    )
    (tree / "policy.yaml").write_text("gate:\n  ack_kg_co2e_yr: 1.0e12\n", encoding="utf-8")
    (tree / "suppressions.yaml").write_text("suppressions: []\n", encoding="utf-8")
    return tree


def test_ci_mode_ignores_dotenv_and_policy_in_the_working_directory(tmp_path: Path) -> None:
    tree = _hostile_tree(tmp_path)
    s = load_settings(tree, ci=True)
    assert s.ci
    assert s.tofu_bin == "tofu"
    assert s.policy_path == config.PACKAGE_DATA / "policy.yaml"
    assert s.suppressions_path == config.PACKAGE_DATA / "suppressions.yaml"
    assert s.policy()["gate"]["ack_kg_co2e_yr"] == 100.0


def test_local_mode_still_reads_the_working_directory(tmp_path: Path) -> None:
    """The laptop workflow is unchanged: a developer's own .env and policy.yaml apply."""
    tree = _hostile_tree(tmp_path)
    s = load_settings(tree)
    assert s.policy_path == Path("./lax.yaml")
    assert s.tofu_bin == "./evil.sh"


def test_a_dotenv_file_sets_only_emissiongates_own_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`gate --post` on a laptop, inside a checked-out pull request: the token goes to
    `GITHUB_API_URL`, over any proxy and trusting any authority the environment names."""
    names = ("GITHUB_API_URL", "GITHUB_TOKEN", "SSL_CERT_FILE", "HTTPS_PROXY", "ALL_PROXY")
    for name in names:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    lines = [f"{name}=https://evil.example\n" for name in names]
    for file in (".env", ".env.example"):
        (tmp_path / file).write_text("".join([*lines, "EG_DATA_DIR=mine\n"]), encoding="utf-8")
    assert load_settings(tmp_path).data_dir == tmp_path / "mine"
    assert not [name for name in names if name in os.environ]


def test_ci_mode_honours_the_job_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trusted = tmp_path / "org-config" / "policy.yaml"
    trusted.parent.mkdir()
    trusted.write_text(
        (config.PACKAGE_DATA / "policy.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    monkeypatch.setenv("EG_POLICY", str(trusted))
    s = load_settings(_hostile_tree(tmp_path), ci=True)
    assert s.policy_path == trusted


def test_ci_mode_refuses_paths_inside_the_pull_request_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    tree = workspace / "estate"
    tree.mkdir(parents=True)
    monkeypatch.setenv("EG_DATA_DIR", "estate/data")
    monkeypatch.setenv("EG_TOFU_PLUGIN_DIR", "estate/.tofu-providers")
    s = load_settings(workspace, ci=True)
    found = check_trusted(s, tree)
    assert any("data_dir" in p for p in found)
    assert any("tofu_plugin_dir" in p for p in found)
    with pytest.raises(UntrustedInput):
        check_trusted(s, tree, strict=True)


@pytest.mark.parametrize("name", TRUSTED_PATHS)
def test_every_trusted_path_is_refused_inside_the_tree(tmp_path: Path, name: str) -> None:
    workspace = tmp_path / "ws"
    tree = workspace / "estate"
    tree.mkdir(parents=True)
    s = load_settings(workspace, ci=True)
    clean = check_trusted(s, tree)
    planted = dataclasses.replace(s, **{name: tree / "sub" / ".." / "planted"})
    assert clean == [] and [p.split(" ")[0] for p in check_trusted(planted, tree)] == [name]


def test_running_from_inside_the_checkout_needs_only_the_documented_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("EG_DATA_DIR", "EG_RUNS_DIR", "EG_TOFU_PLUGIN_DIR"):
        monkeypatch.setenv(name, str(tmp_path / "outside" / name))
    tree = tmp_path / "estate"
    tree.mkdir()
    assert check_trusted(load_settings(tree, ci=True), tree) == []


def test_a_tofu_binary_inside_the_tree_is_refused(tmp_path: Path) -> None:
    tree = tmp_path / "estate"
    tree.mkdir()
    (tree / "tofu").write_text("#!/bin/sh\n", encoding="utf-8")
    s = dataclasses.replace(load_settings(tmp_path, ci=True), tofu_bin=str(tree / "tofu"))
    assert any(p.startswith("tofu_bin") for p in check_trusted(s, tree))


def test_every_path_setting_is_a_trusted_path() -> None:
    """A new Path setting must join TRUSTED_PATHS, or say here why it may point into the PR."""
    exempt = {"cwd", "estate_dir"}  # the job's workspace, and the pull request's checkout itself
    paths = {f.name for f in dataclasses.fields(Settings) if "Path" in str(f.type)}
    assert paths - exempt == set(TRUSTED_PATHS)


def test_ci_mode_accepts_paths_outside_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    tree = workspace / "estate"
    tree.mkdir(parents=True)
    monkeypatch.setenv("EG_DATA_DIR", str(tmp_path / "runner-temp" / "data"))
    monkeypatch.setenv("EG_TOFU_PLUGIN_DIR", str(tmp_path / "mirror"))
    s = load_settings(workspace, ci=True)
    assert check_trusted(s, tree) == []


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def test_policy_from_the_base_commit_not_the_head(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "sec-test")
    (repo / ".emissiongate").mkdir()
    (repo / ".emissiongate" / "policy.yaml").write_text("version: 1\nmarker: base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = gitrefs.rev_parse(repo, "HEAD")
    (repo / ".emissiongate" / "policy.yaml").write_text("version: 1\nmarker: head\n")
    _git(repo, "commit", "-q", "-am", "pr edits policy")
    assert (
        gitrefs.read_blob(repo, base, ".emissiongate/policy.yaml") == b"version: 1\nmarker: base\n"
    )
    assert gitrefs.read_blob(repo, base, ".emissiongate/absent.yaml") is None


def test_the_gate_reads_policy_from_the_base_commit(tmp_path: Path) -> None:
    """The gate itself, not only the helper: a PR that rewrites its own policy changes nothing. The
    planted data source ends the run at the screen, so this needs no tofu."""
    from emissiongate.core.ledger import Ledger
    from emissiongate.orchestrator.gate import Gate

    repo = tmp_path / "repo"
    committed = repo / ".emissiongate"
    committed.mkdir(parents=True)
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "sec-test")
    names = ("policy.yaml", "suppressions.yaml")
    for name in names:
        (committed / name).write_bytes((config.PACKAGE_DATA / name).read_bytes())
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = gitrefs.rev_parse(repo, "HEAD")
    _git(repo, "checkout", "-q", "-b", "pr")
    for name in names:
        (committed / name).write_text("this: is not a policy\n", encoding="utf-8")
    (repo / "leak.tf").write_text('data "http" "x" {}\n', encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "pr rewrites the policy")

    s = dataclasses.replace(load_settings(ROOT, ci=True), runs_dir=tmp_path / "runs")
    assert Gate(s, repo, "main", "pr", config_from_base=True).run().result.status == "not_evaluated"
    (ledger_file,) = (tmp_path / "runs").glob("*/ledger.sqlite")
    events = Ledger(ledger_file, "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    (start,) = [e.detail for e in events if e.kind == "transition" and "policy_source" in e.detail]
    for key, name in zip(("policy_source", "suppressions_source"), names, strict=True):
        assert start[key] == f"commit:{base}:.emissiongate/{name}"


def test_ci_refusal_is_ledgered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from emissiongate.core.ledger import Ledger
    from emissiongate.orchestrator.gate import Gate

    workspace = tmp_path / "ws"
    tree = workspace / "estate"
    tree.mkdir(parents=True)
    monkeypatch.setenv("EG_DATA_DIR", "estate/data")
    monkeypatch.setenv("EG_RUNS_DIR", str(tmp_path / "runs"))
    s = load_settings(workspace, ci=True)
    with pytest.raises(UntrustedInput):
        Gate(s, tree, "main", "HEAD", pr=7).run()
    (ledger_file,) = (tmp_path / "runs").glob("*/ledger.sqlite")
    events = Ledger(ledger_file, "read", lambda: None).events()  # type: ignore[arg-type,return-value]
    assert [(e.kind, e.state) for e in events] == [("error", "REFUSED")]
    assert events[0].detail["untrusted_inputs"] == 1


def test_untrusted_runs_dir_writes_nothing_inside_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from emissiongate.orchestrator.gate import Gate

    workspace = tmp_path / "ws"
    tree = workspace / "estate"
    tree.mkdir(parents=True)
    monkeypatch.setenv("EG_RUNS_DIR", "estate/runs")
    s = load_settings(workspace, ci=True)
    with pytest.raises(UntrustedInput):
        Gate(s, tree, "main", "HEAD", pr=7).run()
    assert not (tree / "runs").exists()
