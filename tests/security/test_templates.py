"""What reaches Markdown without a filter (THREAT_MODEL B5.1), and that HTML is always escaped.

Jinja's own escaping is for HTML. Markdown has the filters of `report/sanitize.py` instead, and
nothing makes a template use them: this does. It goes by names: if a known name, such as a loop's
variable, gets another source, only a reader sees it.
"""

from __future__ import annotations

import re

import pytest
from jinja2 import DictLoader, nodes

from emissiongate.report.render import TEMPLATES, env

# These give a number in a fixed form, or text that is inert.
FILTERS = frozenset(
    {"text", "code", "fence", "checked_login", "kg", "signed", "pct", "usd", "length"}
)
NUMBER = re.compile(r"%\.\d+f")

# Shown as they are. Each is a count, one of our own words, or was checked for its form before.
# If your new value is somebody else's text, give it a filter instead of a line here.
KNOWN = {
    "gate_comment.md.j2": {
        # numbers
        "cost_rows cost_unknown evaluated loop.index one_grid projects_left_out quantified",
        "r.projection_event_id s.ledger_event_id s.quantified seen single",
        # one of a few words that the contract allows, or our own
        "c.change icon label marker priced r.data_origin r.reason_code row.basis s.p.reason_code",
        "s.template scope factors_source other_source credited_source",
        # from the policy of the target branch, which a pull request cannot change
        "gate.ack_label glass.label",
        # git's own hash: only the gate in one job shows it like this, and it asks git
        "r.head_sha",
        # the publish step refuses versions that it does not know
        "methodology",
        # given to a macro, which has a filter for what it shows of them
        "not_quantified other r.exceeded rows s.not_quantified s.other s.rows",
    },
    "pilot.md.j2": {
        "n part whole s.break_glass s.merged s.merged_open s.merged_without_result",
        "s.merged_decreases.count s.merged_increases.count s.merged_suggestions.count",
        "s.proposed_decreases.count s.proposed_increases.count s.pull_requests s.repositories",
        "s.resources_not_assessed s.runs s.suggestions_offered.count s.suggestions_taken.count",
        "code s.data_origin s.runs_sha256",
        # given to a macro: numbers, and their totals
        "s.accepted s.last_status.get() s.needed_acknowledgement s.resources_measurable",
        "s.resources_quantified s.with_suggestions s.with_suggestions_taken",
        "s.merged_decreases s.merged_increases s.merged_suggestions s.proposed_decreases",
        "s.proposed_increases s.suggestions_offered s.suggestions_taken",
        "s.first_run.strftime() s.last_run.strftime() s.grid_tiers|join",
    },
    "pr_body.md.j2": {
        "attempts e record.ledger_event_id resource.count util.datapoints util.window_days",
        "valued_event",
        # our own words; the model's narrative has a filter
        "change cost mode narrative note p.source p.tier p.version[] run_id v.confidence",
        # without a factor for it there is no figure, and no draft
        "resource.instance_type resource.region",
    },
}


def _bare(node: nodes.Node | None, macros: set[str]) -> set[str]:
    """The values in an expression that would be shown as they are."""
    match node:
        case None | nodes.TemplateData() | nodes.Const() | nodes.Compare() | nodes.Not():
            return set()
        case nodes.Filter(name=name) if name in FILTERS:
            return _given(node, macros)
        case nodes.Filter(name="format", node=nodes.Const(value=str(form))) if NUMBER.fullmatch(
            form
        ):
            return set()  # fails for anything but a number
        case nodes.Sub(left=nodes.Filter(name="length")):
            return set()  # so does this
        case nodes.Call(node=nodes.Name(name=name)) if name in macros:
            return _given(node, macros)  # it knows them only by its own names
        case nodes.CondExpr():
            return _bare(node.expr1, macros) | _bare(node.expr2, macros)
        case nodes.Or() | nodes.And():
            return _bare(node.left, macros) | _bare(node.right, macros)
        case _:
            return {_name(node)}


def _given(node: nodes.Filter | nodes.Call, macros: set[str]) -> set[str]:
    values = [*node.args, *(k.value for k in node.kwargs), node.dyn_args, node.dyn_kwargs]
    return {v for value in values for v in _bare(value, macros)}


def _name(node: nodes.Node | None) -> str:
    match node:
        case nodes.Name():
            return node.name
        case nodes.Const():
            return repr(node.value)
        case nodes.Getattr():
            return f"{_name(node.node)}.{node.attr}"
        case nodes.Getitem():
            return f"{_name(node.node)}[]"
        case nodes.Call():
            return f"{_name(node.node)}()"
        case nodes.Filter():
            return f"{_name(node.node)}|{node.name}"
        case _:
            return type(node).__name__


# Ways to show or rename a value that this does not follow. No template needs them.
NOT_FOLLOWED = (
    nodes.Assign,
    nodes.AssignBlock,
    nodes.CallBlock,
    nodes.Extends,
    nodes.FilterBlock,
    nodes.FromImport,
    nodes.Import,
    nodes.Include,
)


def _shown(source: str) -> set[str]:
    tree = env().parse(source)
    assert not [type(n).__name__ for n in tree.find_all(NOT_FOLLOWED)]
    macros = {m.name for m in tree.find_all(nodes.Macro)}
    return {v for out in tree.find_all(nodes.Output) for n in out.nodes for v in _bare(n, macros)}


def test_what_markdown_shows_without_a_filter_is_known() -> None:
    found = {p.name: _shown(p.read_text(encoding="utf-8")) for p in TEMPLATES.glob("*.md.j2")}
    assert found == {name: {v for line in ls for v in line.split()} for name, ls in KNOWN.items()}


@pytest.mark.parametrize(
    ("source", "bare"),
    [
        ("{{ x | text }} {{ 'a' if x else 'b' }} {{ '%.1f' | format(x) }}", set()),
        ("{{ x }}", {"x"}),
        ("{{ x or y | text }}", {"x"}),  # the filter is only for `y`
        ("{{ x | text | replace('a', y) }}", {"x|text|replace"}),
        ("{{ '%s' | format(x) }}", {"'%s'|format"}),
        ("{% macro m(x) %}{{ x }}{% endmacro %}{{ m(y) }}", {"x", "y"}),
        ("{{ x | fence(y) }}", {"y"}),
        ("{{ x - y }} {{ x | length - y }}", {"Sub"}),
        ("{% if a %}{% for b in c %}{{ b.d }}{% endfor %}{% endif %}", {"b.d"}),
    ],
)
def test_a_value_without_a_filter_is_seen(source: str, bare: set[str]) -> None:
    assert _shown(source) == bare


@pytest.mark.parametrize(
    "source",
    [
        "{% set icon = x %}{{ icon }}",
        "{% filter replace('a', x) %}a{% endfilter %}",
        "{% include x %}",
        "{% call x.f() %}{% endcall %}",
    ],
)
def test_what_cannot_be_followed_is_refused(source: str) -> None:
    with pytest.raises(AssertionError):
        _shown(source)


def test_a_template_is_escaped_by_its_name() -> None:
    """A page cannot be made without escaping by mistake, and Markdown is not escaped twice."""
    assert all(p.name.endswith((".html.j2", ".md.j2")) for p in TEMPLATES.iterdir())
    e = env()
    e.loader = DictLoader({"a.html.j2": "{{ x }}", "a.md.j2": "{{ x | text }}"})
    assert e.get_template("a.html.j2").render(x="<b>") == "&lt;b&gt;"
    assert e.get_template("a.md.j2").render(x="<b>") == "&lt;b&gt;"
    assert e.from_string("{{ x }}").render(x="<b>") == "&lt;b&gt;"  # without a name: as a page
