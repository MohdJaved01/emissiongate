"""E1 sandboxed planning (ADR-0024): what tofu inherits and what it can change."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from emissiongate.core.safety import offline_override
from emissiongate.tools import tf

HOSTILE = {
    "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE",
    "AWS_PROFILE": "prod",
    "GITHUB_TOKEN": "x",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "x",
    "TF_CLI_ARGS": "-refresh=true",
    "TF_CLI_ARGS_plan": "-var=x=1",
    "TF_VAR_region": "us-east-1",
    "TF_CLI_CONFIG_FILE": "/home/runner/.terraformrc",
    "TF_PLUGIN_CACHE_DIR": "/tmp/cache",
    "TF_LOG": "TRACE",
    "HTTPS_PROXY": "http://proxy.invalid",
    "no_proxy": "*",
    "HOME": "/home/runner",
    "SOMETHING_NEW": "x",
}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    for key, value in HOSTILE.items():
        monkeypatch.setenv(key, value)
    return tf._env(tmp_path / "home", tmp_path / "data")


def test_tofu_inherits_only_the_allowlist(env: dict[str, str], tmp_path: Path) -> None:
    home = str(tmp_path / "home")
    for key in HOSTILE:
        if key not in ("TF_CLI_CONFIG_FILE", "AWS_ACCESS_KEY_ID"):
            assert env.get(key) in (None, home), key
    assert env["AWS_ACCESS_KEY_ID"] == env["AWS_SECRET_ACCESS_KEY"] == tf.DUMMY_AWS_KEY
    assert env["AWS_EC2_METADATA_DISABLED"] == "true"
    assert "AWS_PROFILE" not in env
    allowed = tf.PASS_THROUGH | set(tf.HOME_VARS)
    allowed |= {"TF_IN_AUTOMATION", "CHECKPOINT_DISABLE", "TF_INPUT", "TF_CLI_CONFIG_FILE"}
    allowed |= {"TF_DATA_DIR", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    allowed |= {"AWS_EC2_METADATA_DISABLED"}
    assert {k.upper() for k in env} <= allowed
    assert env["PATH"] == os.environ["PATH"]


def test_home_and_cli_config_are_empty_and_outside_the_configuration(
    env: dict[str, str], tmp_path: Path
) -> None:
    assert env["HOME"] == env["USERPROFILE"] == env["APPDATA"] == str(tmp_path / "home")
    cli = Path(env["TF_CLI_CONFIG_FILE"])
    assert cli.parent == tmp_path / "home" and cli.read_text(encoding="utf-8") == ""
    assert env["TF_DATA_DIR"] == str(tmp_path / "data")


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file modes")
def test_inputs_are_read_only_in_sandbox_mode(tmp_path: Path) -> None:
    (tmp_path / "m").mkdir()
    for rel in ("main.tf", "m/main.tf"):
        (tmp_path / rel).write_text("locals {}\n", encoding="utf-8")
    tf.read_only(tmp_path)
    for rel in ("main.tf", "m/main.tf"):
        assert not (tmp_path / rel).stat().st_mode & stat.S_IWUSR, rel
        with pytest.raises(PermissionError):
            (tmp_path / rel).write_text("x", encoding="utf-8")
    (tmp_path / "plan.bin").write_bytes(b"")  # tofu's own output still has somewhere to go
    tf._writable(tmp_path)


@pytest.mark.tofu
def test_generated_override_is_tofu_formatted(tmp_path: Path, tofu_missing) -> None:
    # the gate's suggestion checks run `tofu fmt -check` over the workspace, override included
    found = shutil.which("tofu")
    if not found:
        tofu_missing("tofu not available")
    files = {"p.tf": 'provider "aws" {\n  region = "x"\n}\n\nprovider "aws" {\n  alias = "b"\n}\n'}
    (tmp_path / "o.tf").write_text(offline_override(files), encoding="utf-8", newline="\n")
    try:
        proc = subprocess.run(
            [found, "fmt", "-check", "-diff", str(tmp_path / "o.tf")],
            capture_output=True,
            text=True,
            env=tf._env(tmp_path / "home"),
            check=False,
        )
    except OSError as exc:
        tofu_missing(f"tofu cannot run here: {exc}")
    assert proc.returncode == 0, proc.stdout
