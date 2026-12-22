"""The screen's HCL reader (core/hclparse.py, ADR-0023): structure, templates, calls, JSON."""

from __future__ import annotations

import pytest

from emissiongate.core import hclparse as hp


def names(items: tuple[hp.Item, ...]) -> list[tuple[str, tuple[str, ...]]]:
    return [(i.name, i.labels) for i in items]


def test_blocks_labels_and_arguments() -> None:
    items = hp.parse_native(
        '# comment\nresource "aws_instance" web {\n  ami = "a" // trailing\n'
        "  lifecycle {\n    ignore_changes = [tags]\n  }\n}\n/* block */\nlocals { a = 1 }\n"
    )
    assert names(items) == [("resource", ("aws_instance", "web")), ("locals", ())]
    body = items[0].body or ()
    assert [(i.name, i.body is not None) for i in body] == [("ami", False), ("lifecycle", True)]
    assert items[0].line == 2 and body[1].line == 4


def test_expressions_span_lines_inside_brackets_only() -> None:
    items = hp.parse_native("locals {\n  a = [\n    1,\n    2,\n  ]\n  b = { c = 1 }\n}\n")
    assert [i.name for i in items[0].body or ()] == ["a", "b"]


def test_crlf_is_a_newline() -> None:
    items = hp.parse_native('locals {\r\n  a = "x"\r\n}\r\n')
    assert hp.literal((items[0].body or ())[0].expr) == "x"


def test_quoted_string_escapes_are_decoded() -> None:
    items = hp.parse_native('locals {\n  a = "\\u0041\\n\\"$${x}%%{y}"\n}\n')
    assert hp.literal((items[0].body or ())[0].expr) == 'A\n"${x}%{y}'


def test_heredoc_is_a_template_without_escapes() -> None:
    items = hp.parse_native("locals {\n  a = <<-EOT\n    x\\n ${upper(y)}\n    EOT\n  b = 1\n}\n")
    body = items[0].body or ()
    assert [i.name for i in body] == ["a", "b"]
    parts = body[0].expr[0].parts
    assert parts[0].text == "    x\\n " and [c.name for c in hp.calls(body[0].expr)] == ["upper"]
    assert body[1].line == 5


def test_calls_arguments_and_namespaces() -> None:
    items = hp.parse_native(
        'locals {\n  a = format("%s", lower(join(",", ["x", "y"])))\n'
        '  b = provider::aws::arn_parse("x")\n  c = [for v in l : v if (v)]\n}\n'
    )
    body = items[0].body or ()
    calls = hp.calls(body[0].expr)
    assert [c.name for c in calls] == ["format", "lower", "join"]
    assert len(calls[0].args) == 2 and len(calls[2].args) == 2
    ns = hp.calls(body[1].expr)
    assert [(c.name, c.namespaced) for c in ns] == [("provider::aws::arn_parse", True)]
    assert hp.calls(body[2].expr) == []


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        ('"a/b.txt"', ("root", "a/b.txt")),
        ('"${path.module}/t.tpl"', ("module", "t.tpl")),
        ("path.module", ("module", "")),
        ('"${path.module}t.tpl"', None),
        ('"${path.root}/t.tpl"', None),
        ('"${var.x}/t.tpl"', None),
        ("var.x", None),
        ('"a${var.x}"', None),
    ],
)
def test_path_argument(expr: str, expected: tuple[str, str] | None) -> None:
    items = hp.parse_native(f"locals {{\n  a = file({expr})\n}}\n")
    call = hp.calls((items[0].body or ())[0].expr)[0]
    assert hp.path_argument(call.args[0]) == expected


def test_json_shape_matches_native() -> None:
    items = hp.parse_json(
        '{"resource": {"aws_instance": {"a": {"ami": "x"}, "b": [{"ami": "y"}]}},'
        ' "provider": {"aws": [{"region": "r"}, {"alias": "z"}]}, "locals": {"//": "c", "k": 1}}'
    )
    assert names(items) == [
        ("resource", ("aws_instance", "a")),
        ("resource", ("aws_instance", "b")),
        ("provider", ("aws",)),
        ("provider", ("aws",)),
        ("locals", ()),
    ]
    assert [i.name for i in items[4].body or ()] == ["k"]
    assert hp.literal((items[0].body or ())[0].expr) == "x"


def test_json_strings_are_templates_and_duplicates_are_kept() -> None:
    items = hp.parse_json('{"locals": {"a": "${upper(\\"x\\")}"}, "locals": {"b": 1}}')
    assert len(items) == 2
    assert [c.name for c in hp.calls(items[0].expr)] == ["upper"]


@pytest.mark.parametrize("doc", ['{"a": NaN}', "[]", '{"resource": "x"}', "{", '{"a": 1,}'])
def test_json_is_strict(doc: str) -> None:
    with pytest.raises(hp.HCLSyntaxError):
        hp.parse_json(doc)


def test_size_and_depth_limits() -> None:
    with pytest.raises(hp.HCLSyntaxError, match="larger"):
        hp.parse_native("#" * (hp.MAX_CHARS + 1))
    with pytest.raises(hp.HCLSyntaxError, match="nested"):
        hp.parse_native("locals {\n  a = " + '"${' * 100 + "1" + '}"' * 100 + "\n}\n")
    with pytest.raises(hp.HCLSyntaxError, match="nested"):
        hp.parse_json('{"locals": {"a": ' + "[" * 100 + "]" * 100 + "}}")


def test_template_file() -> None:
    parts = hp.parse_template("a ${b} %{ if c }d%{ endif } $${e}\n")
    assert [p.text for p in parts if p.text is not None] == ["a ", " ", "d", " ${e}\n"]
