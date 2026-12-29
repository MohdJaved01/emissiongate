"""The documentation says what the program does, and the site loads nothing else (ADR-0064)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from typer.testing import CliRunner

from emissiongate import __version__
from emissiongate.cli import app

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(Path(name).stem, ROOT / "scripts" / name)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hooks, check_site = _script("site/hooks.py"), _script("check_site.py")
quickstart, examples = _script("check_quickstart.py"), _script("build_example_repos.py")


# ---- what the pages say ----


def test_the_reference_is_what_the_schema_says() -> None:
    """After a change of a key, run scripts/config_reference.py. It refuses one without a text."""
    done = subprocess.run([sys.executable, ROOT / "scripts/config_reference.py", "--check"])
    assert done.returncode == 0


RECIPE = re.compile(r"(?m)^<!-- recipe: (\w+) -->\n```yaml\n(.*?)^```$", re.S)


def _recipes() -> list[tuple[str, str, str]]:
    out = []
    for part in (DOCS / "POLICY_COOKBOOK.md").read_text(encoding="utf-8").split("\n## ")[1:]:
        found = RECIPE.findall(part)
        assert part.count("```yaml") == len(found), f"unmarked block: {part[:40]}"
        kinds = [k for k, _ in found]
        assert kinds in ([], ["config"], ["config", "cases"]), f"{kinds}: {part[:40]}"
        if found:
            out.append((part.split("\n")[0], found[0][1], found[1][1] if found[1:] else ""))
    return out


@pytest.mark.parametrize(("title", "config", "cases"), _recipes(), ids=lambda x: x[:30])
def test_every_recipe_does_what_its_cases_say(
    title: str, config: str, cases: str, tmp_path: Path
) -> None:
    own, tests = tmp_path / "config.yml", tmp_path / "cases.yml"
    own.write_text(config, encoding="utf-8")
    r = CliRunner().invoke(app, ["config", "validate", str(own)])
    assert r.exit_code == 0, r.output
    if not cases:
        return
    tests.write_text(cases, encoding="utf-8")
    r = CliRunner().invoke(app, ["policy", "test", str(tests), "--config", str(own)])
    assert r.exit_code == 0, r.output
    assert r.output.count("ok ") >= len(yaml.safe_load(cases)["cases"]) > 0


def test_the_cookbook_has_recipes() -> None:
    assert len(_recipes()) >= 5


def test_the_quickstart_has_the_commands_that_ci_runs() -> None:
    page = (DOCS / "QUICKSTART.md").read_text(encoding="utf-8")
    found = quickstart.blocks(page)
    assert set(found) == {"example", "local", "workflows"} and page.count("<!-- quick") == 3
    assert "--network none" in found["local"]


def test_the_pilot_guide_takes_only_what_publish_made() -> None:
    """An artefact's name proves nothing: a pull request's own workflow can use ours (B7.10)."""
    page = (DOCS / "PILOT.md").read_text(encoding="utf-8")
    assert "/actions/workflows/emissiongate-publish.yml/runs?event=workflow_run&" in page
    assert "/actions/artifacts" not in page


def test_the_pages_name_a_released_version() -> None:
    """The newest one with a section in the changelog: after a release, RELEASING.md step 6."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"(?m)^## \[(\d+\.\d+\.\d+)\]", changelog)
    for page in (ROOT / "README.md", DOCS / "QUICKSTART.md"):
        named = set(re.findall(r"emissiongate:(\d+\.\d+\.\d+)", page.read_text(encoding="utf-8")))
        assert len(named) == 1 and named <= set(released[:2]), page.name
    newest = ".".join(__version__.split(".")[:2])
    table = (DOCS / "COMPATIBILITY.md").read_text(encoding="utf-8")
    assert re.search(rf"(?m)^\| 0\.\d+ \| {re.escape(newest)} \|", table), "no row for upgrading"


# ---- the site ----


def test_the_site_asks_no_other_host() -> None:
    text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert re.search(r"(?m)^  font: false", text)
    assert not re.search(r"(?m)^(repo_url|extra_javascript|extra_css|extra)\s*:|analytics", text)
    policy = (ROOT / "scripts/site/theme/main.html").read_text(encoding="utf-8")
    (content,) = re.findall(r'http-equiv="Content-Security-Policy" content="([^"]+)"', policy)
    assert content.startswith("default-src 'none';") and "http" not in content


def test_every_page_of_the_site_has_a_place() -> None:
    """In the navigation, or left out on purpose. An index links the decisions and the pack."""
    text = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    left_out = re.findall(r"(?m)^  /(\w+\.md)$", text)
    named = re.findall(r": ([\w/]+\.md)$", text, re.M)
    assert {p.name for p in DOCS.glob("*.md")} == {n for n in named if "/" not in n} | set(left_out)
    assert all((DOCS / n).is_file() for n in named)


@pytest.mark.parametrize(
    ("github", "site"),
    [
        ("Text\n- a\n  - b\n    more\n", "Text\n\n- a\n    - b\n        more\n"),
        ("- [x] **A**\n  text of a\n- b\n", "- [x] **A**\n    text of a\n- b\n"),
        ("1. one\n\n   ```bash\n   cd x\n     y\n   ```\n2. two", None),
        ("Text\n| a |\n|---|\n", "Text\n\n| a |\n|---|\n"),
        ("```yaml\n- a\n  - b\n```\n", "```yaml\n- a\n  - b\n```\n"),
        ("- a\n\nAfter\n", "- a\n\nAfter\n"),
        ("- a\n\n  More\n- b\n", "- a\n\n    More\n\n- b\n"),
        ("> [!WARNING]\n> **Careful.**\n> Now.\n", None),
    ],
)
def test_lists_and_notes_are_turned_into_what_the_site_reads(github: str, site: str | None) -> None:
    special = {
        "1": "1. one\n\n    ```bash\n    cd x\n      y\n    ```\n\n2. two",
        ">": "!!! warning\n\n    **Careful.**\n    Now.\n",
    }
    assert hooks.reflow(github) == (special[github[0]] if site is None else site)


def test_links_that_leave_the_site_lead_to_github() -> None:
    def link(text: str, page: str = "GATE.md") -> str:
        return hooks.links(text, page, {"GATE.md", "adr/README.md", "LOCAL.md"})

    main = f"{hooks.GITHUB}/blob/main"
    assert link("[a](LOCAL.md#x) [b](#y) [c](https://x.invalid)") == (
        "[a](LOCAL.md#x) [b](#y) [c](https://x.invalid)"
    )
    assert link("[a](../SECURITY.md#x)") == f"[a]({main}/SECURITY.md#x)"
    assert link("[`a`](../LOCAL.md)", "adr/0001.md") == "[`a`](../LOCAL.md)"
    assert link("[a](BUILD_PLAN.md)") == f"[a]({main}/docs/BUILD_PLAN.md)"
    assert link("[a](../examples/policies/)") == (
        f"[a]({hooks.GITHUB}/tree/main/examples/policies)"
    )
    assert link("`[a](../SECURITY.md)`") == "`[a](../SECURITY.md)`"
    assert link("```\n[a](../SECURITY.md)\n```") == "```\n[a](../SECURITY.md)\n```"
    with pytest.raises(ValueError, match="leads nowhere"):
        link("[a](../NOT_THERE.md)")


GOOD = (
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
    '<h2 id="x">X</h2><a href="#x">x</a>'
)


@pytest.mark.parametrize(
    ("html", "says"),
    [
        (GOOD, None),
        (GOOD + '<a href="https://x.invalid">a link is not loaded</a>', None),
        ("<p>x</p>", "no Content-Security-Policy"),
        (GOOD.replace("'none'", "'none'; img-src https://x.invalid"), "no Content-Security-Policy"),
        (GOOD + '<script src="https://x.invalid/a.js"></script>', "loads"),
        (GOOD + '<script src="//x.invalid/a.js"></script>', "loads"),
        (GOOD + '<link rel="stylesheet" href="https://x.invalid/a.css">', "loads"),
        (GOOD + '<link rel="preconnect" href="https://x.invalid">', "loads"),
        (GOOD + '<img srcset="a.png 1x, https://x.invalid/a.png 2x">', "loads"),
        (GOOD + '<a href="../gone/">x</a>', "leads nowhere"),
        (GOOD + '<a href="#y">y</a>', "names no heading"),
    ],
)
def test_the_check_of_the_built_site(html: str, says: str | None, tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    found = check_site.problems(tmp_path)
    assert (found == []) if says is None else (len(found) == 1 and says in found[0]), found


def test_an_empty_site_and_a_style_sheet(tmp_path: Path) -> None:
    assert check_site.problems(tmp_path) == ["there are no pages"]
    (tmp_path / "index.html").write_text(GOOD, encoding="utf-8")
    (tmp_path / "a.css").write_text("a{background:url(https://x.invalid/a.png)}", encoding="utf-8")
    assert len(check_site.problems(tmp_path)) == 1


# ---- the example repositories ----


def test_every_example_has_its_parts_and_a_row(tmp_path: Path) -> None:
    page = (DOCS / "EXAMPLES.md").read_text(encoding="utf-8")
    assert examples.names() == ["forks", "minimal", "monorepo", "plan-json"]
    for name in examples.names():
        repo = examples.build(name, tmp_path)
        assert f"/emissiongate-example-{name}/pull/1)" in page
        for file in ("README.md", "LICENSE", ".github/workflows/emissiongate-publish.yml"):
            assert (repo / file).is_file(), f"{name}: {file}"
        text = "".join(p.read_text(encoding="utf-8") for p in (repo / ".github").rglob("*.yml"))
        assert "data-origin: customer" not in text and text.count("data-origin: synthetic") >= 2
        changed = [p for p in (tmp_path / f"{name}.pull-request").rglob("*") if p.is_file()]
        for file in changed:
            before = repo / file.relative_to(tmp_path / f"{name}.pull-request")
            assert before.read_bytes() != file.read_bytes(), "the pull request changes nothing"
        assert changed and (examples.SOURCE / name / "pull-request.md").is_file()


def test_examples_pin_the_same_release_as_the_workflows() -> None:
    pin = re.compile(r"MohdJaved01/emissiongate@([0-9a-f]{40}) # (v[\d.]+)")
    found = {
        m
        for folder in ("workflows", "repositories")
        for p in (ROOT / "examples" / folder).rglob("*.yml")
        for m in pin.findall(p.read_text(encoding="utf-8"))
    }
    assert len(found) == 1
