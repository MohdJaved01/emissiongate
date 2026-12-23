"""Where a resource is written and what a pull request adds (annotations only)."""

from __future__ import annotations

from emissiongate.contracts import SourceBlock
from emissiongate.core.locate import added_lines, first_added, resource_blocks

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


def test_a_block_runs_to_its_closing_brace() -> None:
    blocks = resource_blocks({"app/web.tf": WEB})
    assert blocks["aws_instance.web"] == SourceBlock(path="app/web.tf", start=2, end=8)
    assert blocks["aws_ebs_volume.one"] == SourceBlock(path="app/web.tf", start=10, end=10)


def test_a_name_written_twice_or_a_file_that_does_not_parse_has_no_block() -> None:
    files = {
        "a/main.tf": 'resource "aws_instance" "web" {}\n',
        "b/main.tf": 'resource "aws_instance" "web" {}\n',
        "c/main.tf": 'resource "aws_instance" "broken" {\n',
        "d/main.tf": None,
        "e/readme.md": 'resource "aws_instance" "doc" {}\n',
        "f/main.tf": 'data "aws_instance" "read" {}\nresource "aws_instance" "ok" {}\n',
    }
    assert set(resource_blocks(files)) == {"aws_instance.ok"}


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
