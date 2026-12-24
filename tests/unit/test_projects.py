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


# ---- changes that must not go unseen ----


def orphans(files: dict, changed: str, configured: tuple = (), links: dict | None = None) -> tuple:
    got = select(configured, files, files, [changed], links)
    assert not got.projects, got.projects
    return got.orphans


def test_a_file_read_by_a_directory_no_project_uses_is_named() -> None:
    files = MONOREPO | {
        "svc/main.tf": 'locals {\n  n = yamldecode(file("${path.module}/sizes.yaml"))\n}\n',
        "svc/sizes.yaml": "2",
        "svc/README.md": "x",
    }
    assert orphans(files, "svc/sizes.yaml") == ("svc/sizes.yaml",)
    assert orphans(files, "svc/README.md") == ()


def test_terragrunt_files_are_named() -> None:
    files = {"live/prod/terragrunt.hcl": "x", "live/env.hcl": "x", "modules/a/main.tf": EMPTY}
    assert orphans(files, "live/prod/terragrunt.hcl") == ("live/prod/terragrunt.hcl",)
    assert orphans(files, "live/env.hcl") == ("live/env.hcl",)
    assert orphans(files, "live/prod/.terraform.lock.hcl") == ()
    assert orphans({"packer/x.hcl": "x"}, "packer/x.hcl") == ()


def test_a_variable_file_counts_only_where_it_is_loaded() -> None:
    """The top is called by an example, so OpenTofu ignores its variable file there."""
    files = {
        "main.tf": EMPTY,
        "terraform.tfvars": "n = 2",
        "examples/x/main.tf": ROOT + calls("../.."),
    }
    assert orphans(files, "terraform.tfvars") == ("terraform.tfvars",)


def test_a_change_behind_a_link_is_a_change_of_the_project_with_the_link() -> None:
    files = MONOREPO | {"common/main.tf": ROOT, "app/x.tf": None, "envs/dev/y.txt": "x"}
    listed = (Project("app", "app"), Project("network", "network"), Project("live", "live"))
    for links, changed in (
        ({"app/x.tf": "common/main.tf"}, "common/main.tf"),
        ({"app/x.tf": "common/main.tf"}, "app/x.tf"),
        ({"app": "common"}, "common/main.tf"),
        ({"app": None}, "app"),  # a submodule
    ):
        got = select(listed, files, files, [changed], links)
        assert [p.name for p in got.projects] == ["app"], (links, changed)
    assert got.absent == ("live",)


@pytest.mark.parametrize(
    ("target", "named"),
    [("envs/prod", True), ("envs", True), (None, True), ("docs", False), ("docs/x.md", False)],
)
def test_a_link_that_can_bring_a_project_is_named(target: str | None, named: bool) -> None:
    assert bool(orphans(MONOREPO, "new", links={"new": target})) == named


def test_a_project_the_pull_request_adds_need_not_be_listed_yet() -> None:
    listed = (Project("network", "network"),)
    head = MONOREPO | {"envs/new/main.tf": ROOT, "modules/fleet/x.tf": EMPTY}
    got = select(listed, MONOREPO, head, ["envs/new/main.tf", "modules/fleet/x.tf"])
    assert [p.name for p in got.projects] == ["envs/new"]
    # one that was there is left out by choice, and named
    assert orphans(MONOREPO, "envs/dev/main.tf", listed) == ("envs/dev/main.tf",)


def test_a_file_that_terragrunt_code_reads_is_named() -> None:
    code = 'inputs = yamldecode(file("env.yaml"))'
    files = {"live/prod/terragrunt.hcl": code, "live/prod/env.yaml": "2", "live/prod/x.yaml": "2"}
    assert orphans(files, "live/prod/env.yaml") == ("live/prod/env.yaml",)
    assert orphans(files, "live/prod/x.yaml") == ()


def test_a_word_in_unused_code_is_not_a_file_name() -> None:
    files = MONOREPO | {"modules/unused/main.tf": 'locals {\n  a = "deploy it" # deploy\n}\n'}
    assert orphans(files | {"bin/deploy": "x"}, "bin/deploy") == ()


def test_a_link_below_a_project_belongs_to_it() -> None:
    links = {"envs/prod/files/sizes.yaml": "common/prod-sizes.yaml"}
    got = select((), MONOREPO, MONOREPO, ["common/prod-sizes.yaml"], links)
    assert [p.dir for p in got.projects] == ["envs/prod"]


def test_a_directory_that_becomes_a_project_is_new_too() -> None:
    listed = (Project("network", "network"),)
    base = MONOREPO | {"tools/main.tf": "locals {}\n"}
    got = select(listed, base, base | {"tools/main.tf": ROOT}, ["tools/main.tf"])
    assert [p.name for p in got.projects] == ["tools"]
