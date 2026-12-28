"""The screen's reader against the real OpenTofu parser (ADR-0023, THREAT_MODEL B1).

Each case tries to hide a block from a reader that disagrees with OpenTofu. The screen is safe when
OpenTofu never sees a block that the reader misses: the reader must either see it too or refuse the
file. A config with no providers plans offline, so `tofu` needs no mirror and no network here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from emissiongate.config import load_settings
from emissiongate.core import hclparse as hp
from emissiongate.tools import tf

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.tofu

H = 'output "hidden" {\n  value = "seen"\n}\n'
NATIVE = {
    "heredoc-indented-close": "locals {\n  x = <<EOT\nhi\n  EOT\n}\n" + H,
    "heredoc-nbsp-close": "locals {\n  x = <<EOT\nhi\n\u00a0EOT\n}\n" + H + "EOT\n}\n",
    "heredoc-trailing-text": "locals {\n  x = <<EOT\nhi\nEOT }\n" + H + "EOT\n}\n",
    "heredoc-marker-prefix": "locals {\n  x = <<EOT\nhi\nEOTX\n" + H + "EOT\n}\n",
    "heredoc-tab-close": "locals {\n  x = <<-EOT\nhi\n\tEOT\n}\n" + H,
    "heredoc-interp-at-line-start": (
        'locals {\n  x = <<EOT\n${"a"\n}EOT\n}\n' + H + "locals {\n  z = <<EOT\nEOT\n}\n"
    ),
    "heredoc-in-interpolation": 'locals {\n  x = "${<<EOT\nEOT\n}"\n}\n' + H,
    "block-comment-newline": "locals {\n  a = 1 /*\n*/ }\n" + H,
    "block-comment-hides": "locals {\n  a = 1\n}\n/*\n" + H + "*/\n",
    "hash-in-string": 'locals {\n  a = "# not a comment"\n}\n' + H,
    "slash-in-string": 'locals {\n  a = "x // y /* z"\n}\n' + H,
    "escaped-quote": 'locals {\n  a = "x \\" # y"\n}\n' + H,
    "escaped-backslash": 'locals {\n  a = "x \\\\"\n}\n' + H,
    "interp-brace": 'locals {\n  a = "${ {b = "}"}.b }"\n}\n' + H,
    "interp-newline": 'locals {\n  a = "${\n1}"\n}\n' + H,
    "oneline-blocks": 'locals { a = 1 }\noutput "hidden" { value = "seen" }\n',
    "lone-cr-comment": 'locals {\n  a = 1 # c\routput "hidden" { value = "seen" }\n}\n',
    "lone-cr-line": 'locals {\n  a = 1\n}\routput "hidden" { value = "seen" }\n',
    "formfeed": "locals {\n  a = 1\n}\n\f" + H,
    "vertical-tab": "locals {\n  a = 1\n}\n\v" + H,
    "line-separator": "locals {\n  a = 1 # c\u2028" + H.replace("\n", " ") + "\n}\n",
    "unicode-ident": "locals {\n  \u00e9 = 1\n}\n" + H,
    "nbsp": "locals {\n  a\u00a0= 1\n}\n" + H,
    "dollar-escape": 'locals {\n  a = "$${"\n}\n' + H,
    "heredoc-dollar": "locals {\n  a = <<EOT\n$${\nEOT\n}\n" + H,
    "block-after-brace": "locals {\n  a = 1\n} " + H,
    "bom": "\ufefflocals {\n  a = 1\n}\n" + H,
    "crlf": ("locals {\n  a = 1\n}\n" + H).replace("\n", "\r\n"),
    "comment-at-eof": H + "# last",
}
JSON = {
    "json-dup-key": '{"locals": {"a": 1}, "output": {"hidden": {"value": "seen"}}, "locals": {}}',
    "json-comment-key": '{"//": {"output": 1}, "output": {"hidden": {"value": "seen"}}}',
    "json-array-blocks": '{"output": [{"hidden": {"value": "seen"}}]}',
    "json-label-comment": '{"output": {"//": {"value": "c"}, "hidden": {"value": "seen"}}}',
}


@pytest.fixture(scope="module")
def tofu(tofu_missing) -> str:
    found = shutil.which(load_settings(ROOT).tofu_bin)
    if not found:
        tofu_missing("tofu not available")
    try:
        subprocess.run([found, "version"], capture_output=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        tofu_missing(f"tofu cannot run here: {exc}")
    return found


def _run(tofu: str, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = tf._env(cwd.parent / "home")  # the engine's allowlisted environment
    return subprocess.run(
        [tofu, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=120, check=False
    )


def tofu_sees_hidden(tofu: str, work: Path, name: str, text: str) -> bool:
    work.mkdir()
    (work / name).write_bytes(text.encode("utf-8"))
    empty = work.parent / "no-providers"
    empty.mkdir(exist_ok=True)
    init = ("init", "-backend=false", f"-plugin-dir={empty}", "-no-color")
    if _run(tofu, work, *init).returncode:
        return False
    if _run(tofu, work, "plan", "-refresh=false", "-no-color", "-out=p.bin").returncode:
        return False
    shown = json.loads(_run(tofu, work, "show", "-json", "p.bin").stdout)
    return "hidden" in shown.get("planned_values", {}).get("outputs", {})


def reader_sees_hidden(name: str, text: str) -> bool | None:
    """True or False; None when the reader refuses the file (the screen then refuses the PR)."""
    try:
        items = hp.parse_json(text) if name.endswith(".json") else hp.parse_native(text)
    except hp.HCLSyntaxError:
        return None
    return any(i.name == "output" and i.labels == ("hidden",) for i in items)


CASES = [(f"{k}.tf", v) for k, v in NATIVE.items()] + [(f"{k}.tf.json", v) for k, v in JSON.items()]


@pytest.mark.parametrize(("name", "text"), CASES, ids=[c[0] for c in CASES])
def test_reader_never_misses_a_block_tofu_sees(tofu, tmp_path, name: str, text: str) -> None:
    ours = reader_sees_hidden(name, text)
    if ours is not False:
        return  # seen or refused: safe whatever OpenTofu does
    assert not tofu_sees_hidden(tofu, tmp_path / "c", name, text), name


def test_harness_sees_a_plain_block(tofu, tmp_path) -> None:
    """Without this, a harness that never sees the block would make the test above vacuous."""
    assert tofu_sees_hidden(tofu, tmp_path / "c", "plain.tf", H)
    assert reader_sees_hidden("plain.tf", H) is True


def test_a_plan_runs_no_provisioner(tofu, tmp_path) -> None:
    """The screen lets them through, because only `apply` runs them, and nothing here can apply."""
    config, ran = tmp_path / "c", tmp_path / "ran"
    config.mkdir()
    (config / "main.tf").write_text(
        'resource "terraform_data" "x" {\n  provisioner "local-exec" {\n'
        f'    command = "echo x > {ran.as_posix()}"\n  }}\n}}\n',
        encoding="utf-8",
    )
    (tmp_path / "none").mkdir()  # `terraform_data` is built in: no provider, and so no network
    mirror = f"-plugin-dir={(tmp_path / 'none').as_posix()}"
    init = _run(tofu, config, "init", mirror, "-backend=false", "-input=false", "-no-color")
    plan = _run(tofu, config, "plan", "-refresh=false", "-no-color", "-out=p.bin")
    assert (init.returncode, plan.returncode) == (0, 0), init.stderr + plan.stderr
    assert "terraform_data.x will be created" in plan.stdout and not ran.exists()
