"""Where a resource is written and what a pull request adds (annotations only)."""

from __future__ import annotations

import pytest

from emissiongate.contracts import SourceBlock
from emissiongate.core.locate import Sources, added_lines, first_added
from emissiongate.core.planjson import Config

WEB = """\
# web
resource "aws_instance" "web" {
  ami           = "ami-0synthetic"
  instance_type = "m5.large"
  tags = {
    Note = "} not the end"
  }
}

resource "aws_ebs_volume" "one" { size = 1 }
"""


WEB_NAME, ASG = "aws_instance.web", "aws_autoscaling_group.this"


def config(resources: list[str], modules: dict | None = None) -> Config:
    """A plan's configuration: root resources, and {module: (source, resources, modules)}."""

    def module(names: list[str], calls: dict) -> dict:
        made = [
            {"address": n, "mode": "managed", "type": n.split(".")[0], "name": n.split(".")[1]}
            for n in names
        ]
        return {
            "resources": made,
            "module_calls": {
                k: {"source": v[0], "module": module(*v[1:])} for k, v in calls.items()
            },
        }

    return Config.of({"configuration": {"root_module": module(resources, modules or {})}})


def test_a_block_runs_to_its_closing_brace() -> None:
    names = [WEB_NAME, "aws_ebs_volume.one"]
    src = Sources({"app/web.tf": WEB}, config(names))
    assert src.block(("", WEB_NAME)) == SourceBlock(path="app/web.tf", start=2, end=8)
    assert src.block(("", names[1])) == SourceBlock(path="app/web.tf", start=10, end=10)


def res(name: str) -> str:
    return 'resource "{}" "{}" {{}}\n'.format(*name.split("."))


def path_of(src: Sources, module: str, name: str) -> str | None:
    block = src.block((module, name))
    return block.path if block else None


def test_the_same_name_in_another_directory_is_never_taken() -> None:
    """`this` is what registry modules call their group, and so does some other stack."""
    files = {
        "app/main.tf": 'module "asg" {\n  source = "terraform-aws-modules/autoscaling/aws"\n}\n',
        "other/main.tf": res(ASG),
    }
    app = config([], {"asg": ("terraform-aws-modules/autoscaling/aws", [ASG], {})})
    assert path_of(Sources(files, app), "module.asg", ASG) is None
    assert path_of(Sources(files, config([ASG])), "", ASG) == "other/main.tf"


def test_a_local_module_is_found_by_the_path_it_is_called_with() -> None:
    files = {
        "stacks/app/main.tf": 'module "web" {}\n' + res("aws_instance.x"),
        "modules/web/main.tf": 'module "deep" {}\n',
        "modules/web/deep/main.tf": res(ASG),
        "modules/other/main.tf": res(ASG),
    }
    deep = {"deep": ("./deep", [ASG], {})}
    cfg = config(["aws_instance.x"], {"web": ("../../modules/web", [], deep)})
    src = Sources(files, cfg)
    assert src.root == "stacks/app"
    assert path_of(src, 'module.web["eu"].module.deep[0]', ASG) == "modules/web/deep/main.tf"
    outside = config([], {"web": ("../../../web", [ASG], {})})
    assert path_of(Sources(files, outside, "stacks/app"), "module.web", ASG) is None


def test_two_directories_that_fit_the_plan_are_no_answer() -> None:
    files = {"dev/main.tf": res(WEB_NAME), "prod/main.tf": res(WEB_NAME)}
    assert path_of(Sources(files, config([WEB_NAME])), "", WEB_NAME) is None
    assert path_of(Sources(files, config([WEB_NAME]), "prod"), "", WEB_NAME) == "prod/main.tf"
    assert Sources(files, config([])).root is None and Sources(files, None).root is None


@pytest.mark.parametrize(
    "more",
    [
        {"b.tf": res(WEB_NAME)},  # an override file, or a mistake
        {"b.tf.json": "{}"},
        {"b.tf": 'resource "x" "broken" {'},
        {"b.tf": None},
    ],
)
def test_a_directory_that_may_declare_it_twice_has_no_block(more: dict) -> None:
    files = {"a.tf": res(WEB_NAME)}
    assert path_of(Sources(files, config([WEB_NAME]), ""), "", WEB_NAME) == "a.tf"
    assert path_of(Sources(files | more, config([WEB_NAME]), ""), "", WEB_NAME) is None


PATCH = """\
@@ -1,4 +1,5 @@
 # web
-resource "x"
+resource "aws_instance" "web" {
+  ami = "x"
   a = 1
   b = 2
@@ -20,2 +21,3 @@ resource "x" "y" {
 c
+d
 e
\\ No newline at end of file"""


def test_added_lines_are_numbered_in_the_new_file() -> None:
    assert added_lines(PATCH) == {2, 3, 22}
    assert added_lines(None) == added_lines("") == added_lines("+not in a hunk") == frozenset()


def test_the_first_block_with_an_added_line_is_used() -> None:
    group = SourceBlock(path="asg.tf", start=1, end=9)
    template = SourceBlock(path="lt.tf", start=5, end=8)
    added = {"asg.tf": frozenset({12}), "lt.tf": frozenset({2, 7, 8})}
    assert first_added([group, template], added) == ("lt.tf", 7)
    assert first_added([group], added) is None and first_added([], added) is None
