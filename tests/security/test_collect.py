"""scripts/collect.sh: only plain files leave the sandbox for upload (ADR-0025, THREAT_MODEL B3)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="collect.sh is for Linux runners")


def collect(src: Path, dest: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / "collect.sh"), str(src), str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_plain_files_and_directories_are_copied(tmp_path: Path) -> None:
    (tmp_path / "src" / "run1").mkdir(parents=True)
    (tmp_path / "src" / "run1" / "evaluation.json").write_text("{}", encoding="utf-8")
    proc = collect(tmp_path / "src", tmp_path / "dest")
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / "dest" / "run1" / "evaluation.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("kind", ["symlink", "dangling", "hardlink", "fifo"])
def test_links_and_special_files_are_refused(tmp_path: Path, kind: str) -> None:
    src = tmp_path / "src" / "run1"
    src.mkdir(parents=True)
    secret = tmp_path / "runner-secret"
    secret.write_text("token", encoding="utf-8")
    target = src / "evaluation.json"
    if kind == "symlink":
        target.symlink_to(secret)
    elif kind == "dangling":
        target.symlink_to("/proc/self/environ")
    elif kind == "hardlink":
        os.link(secret, target)
    else:
        os.mkfifo(target)
    proc = collect(tmp_path / "src", tmp_path / "dest")
    assert proc.returncode == 1 and "refusing" in proc.stderr
    assert not any((tmp_path / "dest").rglob("*"))  # nothing is copied


def test_a_missing_source_uploads_nothing(tmp_path: Path) -> None:
    assert collect(tmp_path / "absent", tmp_path / "dest").returncode == 0
    assert not any((tmp_path / "dest").iterdir())
