"""Several projects in one pull request: plans in a directory, one comment (GATE §3c). No tofu."""

from __future__ import annotations

import dataclasses
import subprocess
from pathlib import Path

import plandocs as d
import pytest
from test_gate_plan_mode import WEB, _telemetry, fleet, gate, settings, write  # noqa: F401  (a fixture)

from emissiongate.contracts import GateResult, Projection
from emissiongate.core.projects import Project
from emissiongate.orchestrator.gate import Gate, GateRun, PlanFiles
from emissiongate.orchestrator.publish import load_evaluation


def folder(tmp_path: Path, name: str, **docs: dict | bytes) -> Path:
    path = tmp_path / "plans" / name
    path.mkdir()
    for project, doc in docs.items():
        (path / f"{project}.json").write_bytes(doc if isinstance(doc, bytes) else d.raw(doc))
    return path


def three(tmp_path: Path) -> PlanFiles:
    quiet = d.plan([d.change("aws_vpc.v", "update", {"tags": {}}, {"tags": {"a": "b"}})])
    return PlanFiles(folder(tmp_path, "all", app=fleet(6, 10), data=fleet(10, 9), network=quiet))


def test_three_projects_get_one_comment_with_three_sections(settings, tmp_path: Path) -> None:  # noqa: F811
    run = gate(settings, tmp_path, three(tmp_path))
    r = run.result
    assert [p.name for p in r.projects] == ["app", "data", "network"]
    assert run.comment.count("\n### ") == 3
    app, data, network = (run.comment.index(f"### `{n}`") for n in ("app", "data", "network"))
    assert app < data < network  # by the size of the change
    assert "No change that this check has a figure for." in run.comment[network:]
    # the same address in two projects, and one total
    by = {p.project: p.kg_co2e_yr_after - p.kg_co2e_yr_before for p in r.projections}
    assert {p.address for p in r.projections} == {WEB} and by["app"] == pytest.approx(
        -4 * by["data"]
    )
    assert r.net_kg_co2e_yr == pytest.approx(sum(by.values()))
    assert f"Net change of 3 of 3 changed projects: +{r.net_kg_co2e_yr:.1f}" in run.comment


def test_the_total_decides_and_not_a_single_project(settings, tmp_path: Path) -> None:  # noqa: F811
    one = gate(settings, tmp_path, PlanFiles(folder(tmp_path, "one", a=fleet(2, 3)))).result
    assert one.status == "pass_with_warning"
    later = dataclasses.replace(settings, runs_dir=tmp_path / "r2")
    several = {
        n: d.plan(fleet(2, 3)["resource_changes"], variables={"n": {"value": n}}) for n in "abcde"
    }
    docs = {n: doc | {"configuration": fleet(2, 3)["configuration"]} for n, doc in several.items()}
    all_ = gate(later, tmp_path, PlanFiles(folder(tmp_path, "many", **docs))).result
    assert all_.net_kg_co2e_yr == pytest.approx(5 * one.net_kg_co2e_yr)
    assert all_.status == "ack_required"


def test_a_load_is_of_one_project(settings, tmp_path: Path) -> None:  # noqa: F811
    """`aws_autoscaling_group.web.json` and `web.json` could be of any of them."""
    for file in ("web", WEB):
        _telemetry(tmp_path, file, resource_id=file)
    _telemetry(tmp_path, f"b~{WEB}", resource_id=WEB, project="b")
    plans = PlanFiles(folder(tmp_path, "all", a=fleet(6, 7), b=fleet(6, 8)))
    found = {p.project: p.basis for p in gate(settings, tmp_path, plans).result.projections}
    assert found["a"] == "assumed" and found["b"] != "assumed"


def test_a_project_that_cannot_be_read_fails_the_check(settings, tmp_path: Path) -> None:  # noqa: F811
    plans = PlanFiles(folder(tmp_path, "all", app=fleet(6, 7), broken=b"{}"))
    run = gate(settings, tmp_path, plans)
    assert run.result.status == "not_evaluated" and run.failing
    assert "1 of 2 projects could not be evaluated" in run.comment
    assert run.comment.index("### `broken`: not evaluated") < run.comment.index("### `app`: +")
    assert "Net change of 1 of 2 changed projects" in run.comment


def test_an_increase_beside_an_unread_project_still_needs_a_human(settings, tmp_path: Path) -> None:  # noqa: F811
    """Otherwise a broken project would hide it where "not evaluated" is neutral."""
    run = gate(settings, tmp_path, PlanFiles(folder(tmp_path, "all", app=fleet(2, 60), b=b"{}")))
    assert run.result.status == "ack_required"
    assert "Also not evaluated:" in run.comment


def test_publish_reads_the_projects(settings, tmp_path: Path) -> None:  # noqa: F811
    run = gate(settings, tmp_path, three(tmp_path))
    assert load_evaluation(run.run_dir / "evaluation.json")[0].result == run.result


@pytest.mark.parametrize(
    ("base", "head", "says"),
    [
        ({"a": 1}, {"a": 2, "b": 2}, "do not have a plan for the same projects"),
        ({}, {}, "the directory has no .json file"),
        ({"a#b": 1}, {"a#b": 2}, "not a usable project name"),
    ],
)
def test_directories_that_do_not_fit(
    settings,  # noqa: F811
    tmp_path: Path,
    base: dict,
    head: dict,
    says: str,
) -> None:
    sides = [
        folder(tmp_path, n, **{k: d.plan(resources=[]) for k in docs})
        for n, docs in (("base", base), ("head", head))
    ]
    run = gate(settings, tmp_path, PlanFiles(None, *sides))
    assert run.result.status == "not_evaluated" and says in run.comment


def test_forty_projects_fit_in_a_comment(settings, tmp_path: Path) -> None:  # noqa: F811
    docs = {}
    for n in range(40):
        name = "x" * 60
        rows = [
            d.change(
                f"aws_instance.{kind}{i}-{name}",
                "create",
                None,
                {"region": "eu-west-1", "instance_type": t},
            )
            for i in range(8)
            for kind, t in (("good", "m5.large"), ("odd", "x9.mega"))
        ]
        docs[f"project-{n}"] = d.plan(rows, variables={"n": {"value": n}})
    run = gate(settings, tmp_path, PlanFiles(folder(tmp_path, "all", **docs)))
    assert len(run.comment) < 65_536
    assert run.comment.count("\n### ") == 30 and "10 more projects changed" in run.comment


# ---- projects of the configuration ----


def repository(tmp_path: Path, change: dict[str, str] | None = None) -> Path:
    """Two commits, which change both projects, or only `change`."""
    repo = tmp_path / "repo"
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for n, commit in enumerate(("base", "head")):
        for name in ("app", "live/data"):
            (repo / name).mkdir(parents=True, exist_ok=True)
            text = f'provider "aws" {{\n  region = var.region\n}}\nlocals {{\n  n = {n}\n}}\n'
            text += 'resource "aws_autoscaling_group" "web" {}\n'
            text += 'resource "aws_launch_template" "t" {}\n'
            if not n or change is None:
                (repo / name / "main.tf").write_text(text, encoding="utf-8")
        for name, text in (change or {}).items() if n else ():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        if not n:
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", commit], check=True)
    return repo


def configured(settings, tmp_path: Path, plans: PlanFiles, change=None) -> GateRun:  # noqa: F811
    s = dataclasses.replace(
        settings, projects=(Project("app", "app"), Project("live/data", "live/data"))
    )
    run = Gate(s, repository(tmp_path, change), "main~1", "main", plans=plans)
    run._trusted_settings = lambda *_: (s, *Gate._trusted_settings(run, *_)[1:])  # type: ignore[method-assign]
    return run.run()


def test_a_changed_project_without_a_plan_is_not_evaluated(settings, tmp_path: Path) -> None:  # noqa: F811
    run = configured(settings, tmp_path, PlanFiles(folder(tmp_path, "all", app=fleet(6, 7))))
    assert run.result.status == "not_evaluated"
    assert "### `live/data`: not evaluated" in run.comment
    assert "there is no plan for it" in run.comment


def test_the_region_of_a_project_can_be_a_variable(settings, tmp_path: Path) -> None:  # noqa: F811
    """Both have the same resources, so only the configured directory says which code it is."""

    def doc(name: str) -> dict:
        new = d.asg(4, arn=None)
        t = d.template(arn=None)
        return d.plan(
            [
                d.change(WEB, "create", None, new),
                d.change("aws_launch_template.t", "create", None, t),
            ],
            configs=[d.ASG_CONFIG, d.TEMPLATE_CONFIG],
            region=d.refs("var.region"),
            variables={"region": {"value": "eu-west-1"}, "name": {"value": name}},
        )

    plans = PlanFiles(folder(tmp_path, "all", **{"app": doc("app"), "live-data": doc("data")}))
    r: GateResult = configured(settings, tmp_path, plans).result
    assert [p.name for p in r.projects] == ["app", "live/data"]
    assert [p.quantified for p in r.projections] == [True, True]
    assert all(c.after["region"] == "eu-west-1" for c in r.changes if c.address == WEB)
    p: Projection = r.projections[0]
    assert p.kg_co2e_yr_after > 0


def test_one_plan_is_not_enough_for_two_changed_projects(settings, tmp_path: Path) -> None:  # noqa: F811
    run = configured(settings, tmp_path, write(tmp_path, plan=fleet(6, 7)))
    assert run.result.status == "not_evaluated"
    assert "there is one plan, and 2 projects changed (app, live/data)" in run.comment.replace(
        "\\", ""
    )


@pytest.mark.parametrize(
    ("change", "sure"),
    [
        ({"app/x.tf": "locals {}\n"}, False),  # both projects have the plan's resources
        ({"app/x.tf": "locals {}\n", "live/data/main.tf": ""}, None),  # both changed
        ({"live/data/x.tf": 'resource "aws_vpc" "v" {}\n'}, False),
    ],
)
def test_one_plan_must_be_of_the_project_that_changed(
    settings,  # noqa: F811
    tmp_path: Path,
    change: dict[str, str],
    sure: bool | None,
) -> None:
    run = configured(settings, tmp_path, write(tmp_path, plan=fleet(6, 7)), change)
    assert run.result.status == "not_evaluated" and run.result.projections == []
    if sure is False:
        assert "it is not certain that this is its plan" in run.comment
        assert "Net change" not in run.comment  # there is none to show


def test_one_plan_is_of_the_only_project_with_its_resources(settings, tmp_path: Path) -> None:  # noqa: F811
    vpc = d.plan([d.change("aws_vpc.v", "create", None, {})], configs=[d.config("aws_vpc.v")])
    change = {"app/x.tf": 'resource "aws_vpc" "v" {}\n'}
    run = configured(settings, tmp_path, write(tmp_path, plan=vpc), change)
    assert [(p.name, p.dir, p.reason) for p in run.result.projects] == [("app", "app", None)]
    assert run.result.status == "pass"


def test_code_of_no_project_is_named_with_plans_too(settings, tmp_path: Path) -> None:  # noqa: F811
    change = {"app/x.tf": "locals {}\n", "stray/x.tf": "locals {}\n"}
    quiet = d.plan(resources=[])
    run = configured(settings, tmp_path, PlanFiles(folder(tmp_path, "p", app=quiet)), change)
    assert "no project uses 1 of the changed files" in run.comment


@pytest.mark.parametrize("name", ["prod.json.txt", "prod.JSON", "sub", "gone.json"])
def test_anything_else_in_the_directory_is_refused(settings, tmp_path: Path, name: str) -> None:  # noqa: F811
    """It may be a plan under a wrong name: a check without it would look complete."""
    where = folder(tmp_path, "p", dev=fleet(6, 6))
    if "." in name and name != "gone.json":
        (where / name).write_text("{}", encoding="utf-8")
    else:
        (where / name).mkdir()
    run = gate(settings, tmp_path, PlanFiles(where))
    assert run.result.status == "not_evaluated" and "is not a .json file" in run.comment
