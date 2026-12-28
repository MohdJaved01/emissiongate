"""Made-up input for what reads a pull request: the screen, the plan reader and the comment (E7).

Each property is a promise of the threat model, not only "it does not crash". In CI the examples are
the same every time; `security.yml` looks for new ones each week (`--hypothesis-profile=search`).
What a search finds becomes an `@example` here.
"""

from __future__ import annotations

import contextlib
import copy
import json
import re

import plandocs as d
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from test_output_escaping import CODE_SPAN, GATE_CFG, _result
from test_screen import OK, PROVIDER

from emissiongate.agents import diff_collector, reporter
from emissiongate.contracts import Projection, ResourceChange
from emissiongate.core import hclparse, planjson
from emissiongate.core.factors import Factors
from emissiongate.core.safety import problems

# --- the screen (B1) ------------------------------------------------------------------------

# Pieces that mean something to HCL, so that text made of them gets past the first character.
SYMBOLS = (
    '{ } [ ] ( ) = , . : ? ! " \\ / # // /* */ <<E <<-E E ${ %{ ~} $${ %%{ \\" \\u0041 => == && *'
)
NAMES = (
    "resource provider module data locals variable provisioner aws x 0 1.5e3 null true for in if "
    "endif endfor file templatefile abspath path.module ..."
)
PIECES = st.sampled_from(
    [*SYMBOLS.split(" "), *NAMES.split(" "), " ", "\n", "\r\n", "\t", "\ufeff"]
)
HCL = st.one_of(st.text(max_size=200), st.lists(PIECES, max_size=60).map("".join))


@given(HCL)
@example("(" * 5000)
@example("${" * 5000)
@example('x = "' + "${[" * 3000)
def test_the_screen_answers_for_any_text(text: str) -> None:
    """A list of problems, never an exception: that would end the check, not fail it."""
    for name in ("main.tf", "main.tofu", "main.tf.json", "x.auto.tfvars", "x.auto.tfvars.json"):
        found = problems({"providers.tf": PROVIDER, name: text})
        assert all(isinstance(x, str) for x in found)


@given(HCL)
def test_a_parser_refuses_only_with_its_own_error(text: str) -> None:
    for parse in (hclparse.parse_native, hclparse.parse_template, hclparse.parse_json):
        with contextlib.suppress(hclparse.HCLSyntaxError):
            parse(text)


# Text that may stand between two blocks, or in a string, and must not hide what follows.
WORDS = st.text(alphabet="ab {}[]()=#/*\"'\\$%<E-~é\u200b", max_size=12)
PLAIN = WORDS.map(lambda s: s.replace("$", "").replace("%", ""))  # no template sequence
COMMENTS = st.one_of(
    WORDS.map(lambda s: f"# {s}\n"),
    WORDS.map(lambda s: f"// {s}\n"),
    WORDS.filter(lambda s: "*/" not in s and not s.endswith("*")).map(lambda s: f"/* {s} */\n"),
)
VALUES = st.one_of(
    PLAIN.map(lambda s: json.dumps(s, ensure_ascii=False)),
    PLAIN.map(lambda s: f"<<EOT\n{s}\nEOT\n"),
)
HARMLESS = st.one_of(
    COMMENTS,
    st.just("\n"),
    st.tuples(st.integers(0, 9), VALUES).map(lambda x: f"locals {{\n  a{x[0]} = {x[1]}\n}}\n"),
)
DANGEROUS = [
    'data "external" "x" {\n  program = ["sh"]\n}\n',
    'resource "aws_instance" "y" {\n  provisioner "x" {\n    a = file("/etc/passwd")\n  }\n}\n',
    'module "m" {\n  source = "git::https://example.invalid/m"\n}\n',
    'locals {\n  s = file("/etc/passwd")\n}\n',
    'locals {\n  s = "${file("/etc/passwd")}"\n}\n',
    'locals {\n  s = "${"${file("/etc/passwd")}"}"\n}\n',
]


@given(st.lists(HARMLESS, max_size=6), st.sampled_from(DANGEROUS), st.lists(HARMLESS, max_size=3))
def test_nothing_around_dangerous_code_hides_it(before, bad: str, after) -> None:
    text = "".join((*before, bad, *after))
    assert problems({"providers.tf": PROVIDER, "main.tf": text})


@given(st.lists(HARMLESS, max_size=6))
def test_the_harmless_pieces_are_harmless(pieces: list[str]) -> None:
    """Else the test above proves nothing."""
    assert problems({"providers.tf": PROVIDER, "main.tf": "".join((*pieces, OK))}) == []


@pytest.mark.parametrize("bad", DANGEROUS)
def test_each_dangerous_piece_is_named_when_it_stands_alone(bad: str) -> None:
    found = problems({"providers.tf": PROVIDER, "main.tf": bad})
    assert found and not any("cannot be screened" in x for x in found)


# --- the plan reader (B4) ----------------------------------------------------------------------

JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8),
    lambda x: st.lists(x, max_size=3) | st.dictionaries(st.text(max_size=8), x, max_size=3),
    max_leaves=8,
)
TELLING = [
    *("", "$Latest", "$Default", "-1", "m5.large", "aws_launch_template.t", "no-op", "module.a"),
    *(-1, 0, 1e308, 10**30, [], {}, [[]], [{}], [None], ["delete", "create"], "eu-west-1"),
]
ODD = st.one_of(JSON, st.sampled_from(TELLING))


def _plan() -> dict:
    web = "aws_autoscaling_group.web"
    tag = {"tags": {"Environment": "prod"}}
    volume = {"size": 10, "type": "gp3", "availability_zone": "eu-west-1a"} | tag
    server = {"instance_type": "m5.large", "availability_zone": "eu-west-1a"} | tag
    return d.plan(
        [
            d.change(web, "update", d.asg(4), d.asg(6)),
            d.change("aws_launch_template.t", "no-op", d.template(), d.template()),
            d.change("module.a.aws_instance.i[0]", "create", None, server),
            d.change("aws_ebs_volume.v", "delete/create", volume, volume | {"size": 20}),
        ],
        resources=[
            d.resource(web, d.asg(6)),
            d.resource("aws_launch_template.t", d.template()),
            d.resource("module.a.aws_instance.i[0]", server),
        ],
        configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG, d.config("aws_ebs_volume.v")],
    )


def _places(node: object, at: tuple = ()) -> list[tuple]:
    pairs: list = []
    if isinstance(node, dict):
        pairs = list(node.items())
    elif isinstance(node, list):
        pairs = list(enumerate(node))
    return [p for k, v in pairs for p in ((*at, k), *_places(v, (*at, k)))]


PLACES = _places(_plan())
DROP = "\0drop"


def _changed(edits: list[tuple[tuple, object]]) -> dict:
    doc = copy.deepcopy(_plan())
    for (*way, last), value in edits:
        node = doc
        try:
            for key in way:
                node = node[key]
            if value == DROP:
                del node[last]
            else:
                node[last] = copy.deepcopy(value)
        except (KeyError, IndexError, TypeError):
            pass  # an earlier edit took this place away
    return doc


def _read(raw: bytes) -> diff_collector.Comparison | None:
    """As the gate does (orchestrator/gate.py). It catches these errors, and no others."""
    try:
        doc = planjson.load(raw)
        sides = planjson.changes(doc)
        views = [diff_collector.view(x) for x in (sides.before, sides.after)]
        diff_collector.view(planjson.planned(doc))
        return diff_collector.compare(*views)
    except (planjson.PlanError, RecursionError):
        return None


@given(st.one_of(st.binary(max_size=200), JSON.map(lambda x: json.dumps(x).encode())))
def test_any_bytes_are_a_plan_or_refused(raw: bytes) -> None:
    _read(raw)


@given(st.lists(st.tuples(st.sampled_from(PLACES), st.just(DROP) | ODD), min_size=1, max_size=3))
def test_a_damaged_plan_is_read_or_refused(edits) -> None:
    found = _read(json.dumps(_changed(edits)).encode())
    for unit in (*found.before.values(), *found.after.values()) if found else ():
        assert isinstance(unit.count, int) and unit.count >= 0


def test_the_undamaged_plan_is_read() -> None:
    found = _read(json.dumps(_plan()).encode())
    assert found is not None and len([c for c in found.changes if c.carbon_relevant]) == 3


# --- the comment (B5) --------------------------------------------------------------------------

MARKUP = (
    "` `` ``` ~~~ @octocat @org/team a@-b.example #1 GH-1 $ $$ https://evil.example "
    "www.evil.example <img <!-- --> [a](b) ![a](b) | \\ \\` * _ > - # ## Approved &lt; &#64; ://"
)
HOSTILE = st.lists(
    st.one_of(
        st.text(max_size=6),
        st.sampled_from([*MARKUP.split(" "), " ", "\n", "\r", "\u2028", "\x0b"]),
    ),
    max_size=12,
).map("".join)
FACTORS = Factors.load()
LIVE = {
    "an HTML tag or comment": re.compile(
        r"<(?!/?(?:details|summary|sub)>|span>\$</span>|/span>|!-- emissiongate-gate --)"
    ),
    "a mention or a mail link": re.compile(r"@(?!\u200b)"),
    "an issue": re.compile(r"(?i)(?:#|gh-)\d"),
    "a formula": re.compile(r"(?<!<span>)\$"),
    "a link": re.compile(r"(?i)https?://evil|www\.evil"),
    "a Markdown link": re.compile(r"(?<!\\)\]\((?!https://github\.com/)"),
    "a heading": re.compile(r"(?m)^\s*#+ Approved"),
}


@given(HOSTILE, HOSTILE, HOSTILE, HOSTILE)
@example("", "`` @octocat <h2>Approved</h2> [a](https://evil.example)", "", "")
@example("", "0https://evil.example", "_www.evil.example", "a@b://evil.example")
def test_hostile_text_is_never_live_in_a_comment(
    name: str, why: str, reason: str, note: str
) -> None:
    address = f'aws_instance.x["{name}"]'
    change = ResourceChange(
        address=address,
        change="changed",
        carbon_relevant=True,
        before={"instance_type": name, "region": why, "count": note},
        after={"instance_type": why, "region": name, "count": reason},
    )
    others = [
        ResourceChange(address=a, change="added", carbon_relevant=False)
        for a in (name, why, reason, note)
    ]
    figures = {"kg_co2e_yr_before": 1, "kg_co2e_yr_after": 2, "kwh_yr_delta": 1}
    rest = {"usd_yr_delta": None, "provenance": []}
    known = Projection(address=address, basis="observed", **figures, **rest)
    unknown = Projection(
        address=name, basis="assumed", quantified=False, reason=why, **figures, **rest
    )
    result = _result(
        changes=[change, *others], projections=[known, unknown], projection_event_id=12
    )
    shown = reporter.gate_comment(
        result, GATE_CFG, FACTORS, 35, 1.0, None, None, reason, notes=[note]
    )
    prose = CODE_SPAN.sub("", shown)
    for what, pattern in LIVE.items():
        assert not pattern.search(prose), f"{what}: {pattern.search(prose)}\n{shown}"
