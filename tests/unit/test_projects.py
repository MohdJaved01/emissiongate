"""core.projects: root modules of a repository, and which a pull request changes (GATE §3c)."""

from __future__ import annotations

import pytest

from emissiongate.core import projects
from emissiongate.core.projects import Project, select

ROOT = 'provider "aws" {\n  region = "eu-west-1"\n}\n'
EMPTY = 'resource "aws_instance" "a" {}\n'


def calls(source: str) -> str:
    return f'module "m" {{\n  source = "{source}"\n}}\n'


MONOREPO = {
    "envs/prod/main.tf": ROOT + calls("../../modules/fleet"),
    "envs/dev/main.tf": ROOT + calls("../../modules/fleet"),
    "network/main.tf": 'terraform {\n  backend "s3" {}\n}\n' + EMPTY,
    "modules/fleet/main.tf": EMPTY + calls("./inner"),
    "modules/fleet/inner/main.tf": EMPTY,
    "modules/unused/main.tf": EMPTY,
    "docs/readme.md": "x",
}


def dirs(changed: list[str], base: dict | None = None, head: dict | None = None) -> list[str]:
    base = MONOREPO if base is None else base
    return [p.dir for p in select((), base, base if head is None else head, changed).projects]


@pytest.mark.parametrize(
    ("changed", "found"),
    [
        (["envs/prod/main.tf"], ["envs/prod"]),
        (["envs/prod/user_data.sh"], ["envs/prod"]),
        (["envs/prod/scripts/user_data.sh"], ["envs/prod"]),
        (["modules/fleet/main.tf"], ["envs/dev", "envs/prod"]),
        (["modules/fleet/inner/main.tf"], ["envs/dev", "envs/prod"]),
        (["network/main.tf", "envs/dev/main.tf"], ["envs/dev", "network"]),
        (["docs/readme.md"], []),
        ([], []),
    ],
)
def test_the_projects_a_file_belongs_to(changed: list[str], found: list[str]) -> None:
    assert dirs(changed) == found


def test_the_top_directory_is_one_project_without_a_name() -> None:
    """As before there were projects: also for a file that is no configuration."""
    files = {"main.tf": EMPTY + calls("./modules/a"), "modules/a/main.tf": EMPTY}
    for changed in ("main.tf", "modules/a/main.tf", "README.md", "scripts/x.sh"):
        got = select((), files, files, [changed])
        assert got.projects == (Project(),) and got.known == 1 and not got.orphans


def test_a_top_directory_beside_others_has_a_name() -> None:
    files = MONOREPO | {"main.tf": EMPTY}
    assert [p.name for p in select((), files, files, ["main.tf"]).projects] == ["."]


@pytest.mark.parametrize(
    ("changed", "orphans"),
    [
        (["modules/unused/main.tf"], ("modules/unused/main.tf",)),
        (["envs/prod/big.tfvars"], ("envs/prod/big.tfvars",)),  # only read when it is asked for
        (["envs/prod/x.auto.tfvars"], ()),
        (["docs/readme.md"], ()),
    ],
)
def test_changed_code_that_no_project_uses_is_named(changed: list[str], orphans: tuple) -> None:
    assert select((), MONOREPO, MONOREPO, changed).orphans == orphans


def test_added_and_removed_projects_and_calls_count() -> None:
    without = {k: v for k, v in MONOREPO.items() if not k.startswith("network")}
    assert dirs(["network/main.tf"], without, MONOREPO) == ["network"]
    assert dirs(["network/main.tf"], MONOREPO, without) == ["network"]
    # The head no longer calls the module it changes; the base still did.
    head = MONOREPO | {"envs/prod/main.tf": ROOT, "modules/fleet/main.tf": ""}
    assert "envs/prod" in dirs(["modules/fleet/main.tf"], MONOREPO, head)


def test_a_file_the_code_names_belongs_to_the_project() -> None:
    files = MONOREPO | {
        "envs/prod/sizes.tf": 'locals {\n  s = yamldecode(file("../../shared/sizes.yaml"))\n}\n',
        "shared/sizes.yaml": "n: 1",
    }
    assert dirs(["shared/sizes.yaml"], files) == ["envs/prod"]


@pytest.mark.parametrize("text", ['resource "aws_instance" {{{\n', None])
def test_code_that_cannot_be_read_is_a_project(text: str | None) -> None:
    """So the gate says that it cannot be read, and does not leave it out."""
    files = MONOREPO | {"modules/unused/main.tf": text}
    assert dirs(["modules/unused/main.tf"], files) == ["modules/unused"]


def test_json_syntax() -> None:
    files = {
        "a/main.tf.json": '{"provider": {"aws": {}}, "module": {"m": {"source": "../b"}}}',
        "b/main.tf": EMPTY,
    }
    assert dirs(["b/main.tf"], files) == ["a"]


CONFIGURED = (
    Project("app", "app (prod)", "prod", ("app/prod.tfvars",)),
    Project("app", "app (dev)", "dev", ("app/dev.tfvars",)),
    Project("envs/prod", "prod"),
)


@pytest.mark.parametrize(
    ("changed", "names"),
    [
        (["app/prod.tfvars"], ["app (prod)"]),  # not of the other workspace
        (["app/main.tf"], ["app (prod)", "app (dev)"]),
        (["envs/prod/main.tf"], ["prod"]),
        (["envs/dev/main.tf"], []),  # not in the list, so not a project
    ],
)
def test_configured_projects(changed: list[str], names: list[str]) -> None:
    files = MONOREPO | {
        "app/main.tf": ROOT,
        "app/prod.tfvars": "n = 1",
        "app/dev.tfvars": "n = 1",
    }
    got = select(CONFIGURED, files, files, changed)
    assert [p.name for p in got.projects] == names
    assert bool(got.orphans) == (not names)
    assert "app" in got.shared and "envs/prod" not in got.shared


def test_a_module_of_two_projects_is_shared() -> None:
    got = select((), MONOREPO, MONOREPO, ["modules/fleet/main.tf"])
    assert got.shared == {"modules/fleet", "modules/fleet/inner"} and got.known == 3


def test_modules_that_call_each_other_end() -> None:
    files = {"a/main.tf": ROOT + calls("../b"), "b/main.tf": calls("../a")}
    assert projects.used("a", projects.folders(files)) == {"a", "b"}
