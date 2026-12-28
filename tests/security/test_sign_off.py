"""Who has to sign off a commit, and what counts as a sign-off (ADR-0058). No network."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_sign_off.py"
OWNER, BOT = "owner", "dependabot[bot]"
SHA = "0123456789abcdef"
SIGNED = "Fix it\n\nWhy.\n\nSigned-off-by: Ada Example <ada@example.org>"


def commit(message: str, login: str | None = "ada", *, email: str = "ada@example.org", **more):
    author = None if login is None else {"login": login, "type": "Bot" if "[" in login else "User"}
    return {
        "sha": SHA,
        "author": author,
        "parents": [{}],
        "commit": {"message": message, "author": {"email": email}},
    } | more


def run(
    tmp_path: Path, commits: object, by: str = "ada", count: int = 1, head: str = SHA
) -> tuple[int, str]:
    file = tmp_path / "commits.json"
    file.write_text(json.dumps(commits), encoding="utf-8")
    args = ["--count", str(count), "--head", head, "--opened-by", by, "--owner", OWNER]
    done = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(file), *args], capture_output=True, text=True
    )
    return done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("entry", "by"),
    [
        (commit(SIGNED), "ada"),
        (commit(SIGNED.replace("ada@", "ADA@") + "\nCo-authored-by: B <b@example.org>"), "ada"),
        (commit(SIGNED.replace("\n", "\r\n")), "ada"),
        (commit(SIGNED, None), "ada"),  # an address GitHub does not know
        (commit("Fix", OWNER), OWNER),
        (commit("Bump x", BOT), BOT),
        (commit(SIGNED, parents=[{}, {}]), "ada"),
        (commit(SIGNED), OWNER),  # the owner hands in what somebody else signed
    ],
)
def test_signed_off_or_nothing_to_sign(tmp_path: Path, entry: dict, by: str) -> None:
    assert run(tmp_path, [[entry]], by)[0] == 0


@pytest.mark.parametrize(
    ("entry", "by"),
    [
        (commit("Fix it"), "ada"),
        (commit(SIGNED, email="someone@example.org"), "ada"),
        (commit(SIGNED + "\n\nOne more thing."), "ada"),  # not at the end: it may be a quotation
        (commit("Fix\n\nSigned-off-by: ada@example.org"), "ada"),
        (commit("Fix", OWNER), "ada"),  # the owner's address in somebody else's pull request
        (commit("Bump x", BOT), "ada"),
        (commit(SIGNED, OWNER), "ada"),  # signed in the owner's name by somebody else
        (commit(SIGNED, "victim"), "ada"),
        (commit("Merge main", parents=[{}, {}]), "ada"),  # a merge can hold any change
        (commit("Fix", "ada"), OWNER),  # somebody else's commit in the owner's
        (commit(SIGNED, "an-agent[bot]"), "an-agent[bot]"),
    ],
)
def test_not_signed_off(tmp_path: Path, entry: dict, by: str) -> None:
    code, out = run(tmp_path, [[entry]], by)
    assert code == 1 and "0123456789ab: " in out
    assert "@example.org" not in out  # logs are public


def test_every_page_and_every_commit_counts(tmp_path: Path) -> None:
    good, bad = commit(SIGNED), commit("Fix it")
    assert run(tmp_path, [[good], [good]], count=2)[0] == 0
    assert run(tmp_path, [[good], [bad]], count=2)[0] == 1
    assert run(tmp_path, [[good]], head="f" * 16)[0] == 2  # pushed to while the check ran


@pytest.mark.parametrize("doc", [[], [[]], {}, None, [[{}]], [["x"]], [[commit(SIGNED)] * 2]])
def test_a_list_that_is_not_all_of_it_is_no_pass(tmp_path: Path, doc: object) -> None:
    assert run(tmp_path, doc)[0] == 2
