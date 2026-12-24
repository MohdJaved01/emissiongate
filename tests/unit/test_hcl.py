"""core.hcl: replacing one value in code people wrote, and nothing else (ADR-0040)."""

from __future__ import annotations

import pytest

from emissiongate.core import hcl

LABELS = ("aws_launch_template", "web")
KEY = "instance_type"
REAL = """# a comment with instance_type = "x" and a brace {
resource "aws_launch_template" "other" {
  instance_type = "m5.large"
}
resource "aws_launch_template" "web" {
    # instance_type = "old"
    name = "web-${var.env}" # not "instance_type"
    user_data = <<-EOT
      instance_type = "not this"
    EOT
    block_device_mappings {
      instance_type = "nor this"
    }
    tags = { instance_type = "nor {this}" }
    instance_type =    %s   # why it is this size
    image_id = data.aws_ami.web.id
}
"""


def put(text: str, value: str = '"m7g.large"', key: str = KEY) -> str:
    return hcl.set_attribute(text, "resource", LABELS, key, value)


@pytest.mark.parametrize("old", ['"m5.large"', "var.type", "local.types.web", "null", '"a\\"b{"'])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_only_the_value_changes(old: str, ending: str) -> None:
    text = (REAL % old).replace("\n", ending)
    assert put(text) == (REAL % '"m7g.large"').replace("\n", ending)
    assert hcl.get_attribute(text, "resource", LABELS, KEY) == old


def test_mixed_line_endings_stay_as_they_are() -> None:
    text = (REAL % '"m5.large"').replace("brace {\n", "brace {\r\n").replace("EOT\n", "EOT\r\n")
    assert put(text) == text.replace('   "m5.large"   #', '   "m7g.large"   #')


@pytest.mark.parametrize(
    "computed",
    [
        'var.big ? "m5.xlarge" : "m5.large"',
        'lookup(var.types, "web")',
        "var.types[0]",
        '"${var.family}.large"',
        "upper(var.x)",
        "[1]",
        "{ a = 1 }",
    ],
)
def test_a_computed_value_is_not_replaced(computed: str) -> None:
    """The logic would be lost, for example the size of every other environment."""
    with pytest.raises(ValueError, match="is computed"):
        put(REAL % computed)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "not found"),
        ('resource "aws_launch_template" "web" {}\n', "attribute instance_type not found"),
        ('resource "aws_launch_template" "web" {}\n' * 2, "more than once"),
        (
            'resource "aws_launch_template" "web" {\n  instance_type = 1\n  instance_type = 2\n}\n',
            "given twice",
        ),
    ],
)
def test_what_is_not_there_once_is_refused(text: str, why: str) -> None:
    with pytest.raises(KeyError, match=why):
        put(text)


def test_code_that_cannot_be_read_is_refused() -> None:
    with pytest.raises(ValueError):
        put(REAL % '"m5.large"' + "{")


def test_a_comment_keeps_its_column_only_beside_another() -> None:
    """As `tofu fmt` writes it."""
    two = """resource "aws_launch_template" "web" {
  instance_type = "m5.24xlarge" # a
  image_id      = "ami-1"       # b
}
"""
    assert put(two) == two.replace('"m5.24xlarge" #', '"m7g.large"   #')
    one = two.replace("       # b", "")
    assert put(one) == one.replace("m5.24xlarge", "m7g.large")


def test_an_expression_over_several_lines_is_found_whole() -> None:
    text = 'resource "aws_launch_template" "web" {\n  x = [\n    1, # ]\n    2\n  ]\n  y = 1\n}\n'
    assert hcl.get_attribute(text, "resource", LABELS, "x") == "[\n    1, # ]\n    2\n  ]"
    assert hcl.get_attribute(text, "resource", LABELS, "z") is None
    assert put(text, "2", "y").endswith("  y = 2\n}\n")


def test_blocks_are_added_with_the_files_line_endings() -> None:
    for text in ("a = 1", "a = 1\n", "a = 1\n\n"):
        assert hcl.append_blocks(text, ["b {\n}"]) == "a = 1\n\nb {\n}\n"
    assert hcl.append_blocks("a = 1\r\n", ["b {\n}"]) == "a = 1\r\n\r\nb {\r\n}\r\n"


def test_names_of_blocks() -> None:
    text = 'resource aws_vpc a {}\n/* resource "aws_vpc" "b" {} */\nresource "aws_eip" "c" {}\n'
    assert hcl.block_names(text, "resource") == [("aws_vpc", "a"), ("aws_eip", "c")]
    assert hcl.block_names(text, "resource", "aws_vpc") == [("aws_vpc", "a")]
