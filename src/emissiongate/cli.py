"""EmissionGate command line. The only module that prints; everything else logs."""

from __future__ import annotations

import functools
import json
import os
import sys
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from emissiongate.config import PACKAGE_DATA, load_settings, load_yaml
from emissiongate.report.render import published_delta

if TYPE_CHECKING:
    from emissiongate.config import Settings
    from emissiongate.core.consumer import ConsumerConfig
    from emissiongate.core.policy import Policy
    from emissiongate.core.policyfile import Suppression
    from emissiongate.orchestrator.telemetry import Done
    from emissiongate.tools.scm import Fixes

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(
            encoding="utf-8", errors="replace"
        )  # Windows consoles default to cp1252
console = Console()
app = typer.Typer(
    help="EmissionGate: what an infrastructure change does to electricity use and emissions.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,  # its box can show the values of variables, and so a token
)


@app.callback()
def _start() -> None:
    # Windows looks for a program in the current directory before PATH, and that may be someone
    # else's branch with a git.exe in it (THREAT_MODEL B2.8).
    os.environ["NODEFAULTCURRENTDIRECTORYINEXEPATH"] = "1"  # case does not matter there
    from emissiongate import logs

    try:
        logs.setup(sys.stderr)
    except ValueError as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(2) from exc


config_app = typer.Typer(help="A repository's or an organisation's configuration.")
app.add_typer(config_app, name="config", no_args_is_help=True)


policy_app = typer.Typer(help="Check a policy, and what it makes of a change.")
app.add_typer(policy_app, name="policy", no_args_is_help=True)

ORG = typer.Option(None, help="The organisation's config.yml, or the directory it is in.")


def _own_config(path: Path) -> ConsumerConfig:
    """The repository's `config.yml`, refused where the gate would refuse it."""
    from emissiongate.core.consumer import ConfigError, read
    from emissiongate.orchestrator.configuration import WHOLE

    if path.is_symlink() or path.parent.is_symlink():
        raise ConfigError("the gate does not follow a symlink")
    if not path.is_file():
        raise ConfigError("there is no such file")
    if path.name != "config.yml":
        raise ConfigError("the gate reads only a file named config.yml")
    beside = [n for n in ("config.yaml", *WHOLE.values()) if (path.parent / n).exists()]
    if beside:
        raise ConfigError(f"the gate refuses it together with {', '.join(beside)} beside it")
    found, old = read(path.read_bytes())
    _show_outdated(old)
    return found


def _show_outdated(old: Iterable[str]) -> None:
    for x in old:
        console.print(f"  to change: {x}", markup=False)


def _in_force(config: Path | None, org_config: Path | None) -> Policy:
    """The policy of the package, changed by the files that are given."""
    from emissiongate.core.policy import Policy
    from emissiongate.orchestrator.configuration import effective, organisation

    org = None
    if org_config:
        org, _, old = organisation(org_config)
        _show_outdated(old)
    own = _own_config(config) if config else None
    return Policy.from_docs(*effective(load_settings(ci=True), org, own))


def _show_expired(policy: Policy) -> None:
    for e in policy.expired(datetime.now(UTC).date()):
        what = "every suggestion" if e.intervention == "*" else e.intervention
        console.print(
            f"  expired on {e.until}: {what} for {e.resource_id} (owner: {e.owner})", markup=False
        )


@config_app.command("validate")
def config_validate(
    path: Path = typer.Argument(
        Path(".emissiongate/config.yml"), help="The repository's configuration."
    ),
    org_config: Path | None = ORG,
) -> None:
    """Check a configuration and print the gate settings it leads to. Exit 2 if it is refused."""
    from emissiongate.core.consumer import ConfigError

    try:
        policy = _in_force(path, org_config)
    except ConfigError as exc:
        console.print(f"{path}: {exc}", markup=False)
        raise typer.Exit(2) from exc
    console.print(f"{path}: valid. The gate uses:", markup=False)
    for key, value in policy.gate.items():
        console.print(f"  {key}: {value}", markup=False)
    _show_expired(policy)


@policy_app.command("validate")
def policy_validate(
    path: Path = typer.Argument(..., help="An organisation's config.yml, or a whole policy.yaml."),
) -> None:
    """Check an organisation's file, or one that replaces every default. Exit 2 if it is refused."""
    from emissiongate.core.consumer import document
    from emissiongate.core.policy import Policy, PolicyError
    from emissiongate.orchestrator.configuration import WHOLE

    settings = load_settings(ci=True)
    try:
        if path.name in WHOLE.values():
            whole = {k: load_yaml(getattr(settings, f"{k}_path")) for k in WHOLE}
            key = next(k for k, name in WHOLE.items() if name == path.name)
            whole[key] = document(path.read_bytes())
            policy = Policy.from_docs(whole["policy"], whole["suppressions"])
        else:
            policy = _in_force(None, path)
    except (PolicyError, OSError) as exc:
        console.print(f"{path}: {exc}", markup=False)
        raise typer.Exit(2) from exc
    console.print(f"{path}: valid.", markup=False)
    _show_expired(policy)


@policy_app.command("test")
def policy_test(
    cases: list[Path] = typer.Argument(..., help="Files with cases (docs/CONFIGURATION.md)."),
    config: Path | None = typer.Option(None, help="The repository's config.yml."),
    org_config: Path | None = ORG,
) -> None:
    """Run made-up changes through a policy. Exit 1 if one comes out other than expected, 2 if a
    file cannot be read. Without files, the policy is the package's."""
    from emissiongate.core import policytest
    from emissiongate.core.consumer import ConfigError

    where = config or org_config
    try:
        policy = _in_force(config, org_config)
        found = []
        for where in cases:
            found += policytest.run(
                policytest.parse(where.read_bytes()), policy, datetime.now(UTC).date()
            )
    except (ConfigError, OSError) as exc:
        console.print(f"{where}: {exc}", markup=False)
        raise typer.Exit(2) from exc
    for o in found:
        console.print(f"{'FAIL' if o.wrong else 'ok  '} {o.name}", markup=False)
        for line in o.wrong:
            console.print(f"     {line}", markup=False)
    failed = sum(bool(o.wrong) for o in found)
    console.print(f"{len(found)} cases, {failed} failed.")
    raise typer.Exit(1 if failed else 0)


@policy_app.command("schema")
def policy_schema(
    kind: str = typer.Argument("policy", help="config, policy or suppressions."),
) -> None:
    """Print the JSON Schema of one of the files, for editors."""
    from emissiongate.core.consumer import SCHEMAS, schema

    if kind not in SCHEMAS:
        console.print(f"it must be one of {', '.join(SCHEMAS)}")
        raise typer.Exit(2)
    typer.echo(schema(kind), nl=False)


@config_app.command("schema")
def config_schema() -> None:
    """Print the JSON Schema of config.yml, for editors."""
    from emissiongate.core.consumer import schema

    typer.echo(schema(), nl=False)


ledger_app = typer.Typer(help="The record of a run.")
app.add_typer(ledger_app, name="ledger", no_args_is_help=True)
evidence_app = typer.Typer(help="Check, export or copy the evidence of a run (docs/EVIDENCE.md).")
app.add_typer(evidence_app, name="evidence", no_args_is_help=True)
RUN = typer.Argument(..., help="The directory of the run, with evidence.json.")


def _unreadable(exc: Exception) -> typer.Exit:
    console.print(f"Cannot use it: {exc}", markup=False, soft_wrap=True)
    return typer.Exit(2)


def _problems(found: Iterable[str]) -> None:
    for x in found:
        console.print(f"- {x}", markup=False, soft_wrap=True)


@ledger_app.command("verify")
def ledger_verify(
    path: Path = typer.Argument(..., help="A ledger.sqlite, or the directory of a run."),
    head: str = typer.Option("", help="The hash the last row must have, if you kept it."),
) -> None:
    """Find any edit of a ledger. Exit 1: it was changed. Exit 2: it cannot be read."""
    from emissiongate.core.ledger import LedgerReadError, verify
    from emissiongate.orchestrator import evidence

    folder = path if path.is_dir() else path.parent
    file = path / evidence.LEDGER if path.is_dir() else path
    try:
        if not head and (folder / evidence.EVIDENCE).is_file():
            head = evidence.read(folder).ledger_head
        found = verify(file, head or None)
    except (LedgerReadError, evidence.EvidenceError) as exc:
        raise _unreadable(exc) from None
    if found.problems:
        console.print("The ledger is not as it was written:")
        _problems(found.problems)
        raise typer.Exit(1)
    console.print(f"{found.events} events, none changed. Last hash: {found.head}", soft_wrap=True)
    if not head:
        console.print("Nothing here says where it should end, so events cut off do not show.")


@evidence_app.command("verify")
def evidence_verify(run: Path = RUN) -> None:
    """Check every file of a run and its ledger. Exit 1: changed. Exit 2: no usable evidence."""
    from emissiongate.orchestrator import evidence

    try:
        found = evidence.check(run)
    except evidence.EvidenceError as exc:
        raise _unreadable(exc) from None
    e = found.evidence
    if found.problems:
        console.print(f"{e.run_id[:100]} is not as it was written:", markup=False)
        _problems(found.problems)
        raise typer.Exit(1)
    console.print(
        f"{e.run_id}: {len(e.files)} files and {e.ledger_events} events, none changed.\n"
        f"sha256 of evidence.json: {found.sha256}",
        markup=False,
        soft_wrap=True,
    )
    console.print("Who wrote it is not checked here: that is what a signature is for.")


@evidence_app.command("export")
def evidence_export(
    runs: list[Path] = typer.Argument(..., help="Directories of runs, with evidence.json."),
    out: Path | None = typer.Option(None, "--out", help="A file. [default: standard output]"),
    form: str = typer.Option(
        "jsonl", "--format", help="jsonl: all of it. otlp: OpenTelemetry spans, without names."
    ),
) -> None:
    """The runs and their events as JSON Lines, for a log system or an OpenTelemetry collector."""
    from emissiongate.orchestrator import evidence, export

    if form not in ("jsonl", "otlp"):
        console.print("--format must be jsonl or otlp")
        raise typer.Exit(2)
    try:
        each = export.otlp if form == "otlp" else export.lines
        text = "".join(f"{x}\n" for run in runs for x in each(run))
    except evidence.EvidenceError as exc:
        raise _unreadable(exc) from None
    if out:
        out.write_text(text, encoding="utf-8", newline="\n")
    else:
        typer.echo(text, nl=False)


@evidence_app.command("summary")
def evidence_summary(
    runs: list[Path] = typer.Argument(..., help="Runs, or directories with downloaded artefacts."),
    merged: Path | None = typer.Option(
        None,
        "--merged",
        help="JSON of `gh pr list --state merged --json number,headRefOid`, for one repository.",
    ),
    as_json: bool = typer.Option(False, "--json", help="As JSON, unrounded."),
) -> None:
    """Add up the gate's results over a period, without names (docs/PILOT.md). Exit 2: a run was
    changed or cannot be read."""
    from emissiongate.orchestrator import evidence, pilot
    from emissiongate.report.render import render_pilot

    try:
        found = pilot.summarise(runs, merged)
    except evidence.EvidenceError as exc:
        raise _unreadable(exc) from None
    typer.echo(found.model_dump_json(indent=1) if as_json else render_pilot(found))


@evidence_app.command("pseudonymise")
def evidence_pseudonymise(
    run: Path = RUN,
    out: Path = typer.Option(..., "--out", help="A new directory for the copy."),
) -> None:
    """Copy a gate run without names or reasons. The key is in EG_PSEUDONYM_KEY."""
    from emissiongate.orchestrator import evidence, pseudonyms

    try:
        pseudonyms.pseudonymise(run, out, os.environ.get("EG_PSEUDONYM_KEY", ""))
    except evidence.EvidenceError as exc:
        raise _unreadable(exc) from None
    console.print(f"Written to {out}", markup=False, soft_wrap=True)


def _replay(run: Path) -> None:
    from emissiongate.core.factors import Factors
    from emissiongate.orchestrator import evidence

    try:
        checked = evidence.check(run)
        found = evidence.replay_run(run, Factors.load())
    except evidence.EvidenceError as exc:
        raise _unreadable(exc) from None
    wrong = [*checked.problems, *(f"replayed differently: {x}" for x in found.differences)]
    if wrong:
        console.print("The stored result was not reproduced:")
        _problems(wrong)
        raise typer.Exit(1)
    console.print(
        f"Reproduced exactly: {found.status}, {found.net_kg_co2e_yr:+.1f} kgCO2e/yr", markup=False
    )
    _problems(found.notes)


@app.command()
def estate(
    seed: int = typer.Option(42, help="Seed for the synthetic estate."),
    out: Path | None = typer.Option(None, help="Data directory (default: data/)."),
    terraform_out: Path | None = typer.Option(None, help="Terraform directory (EG_ESTATE_DIR)."),
    telemetry_only: bool = typer.Option(
        False, "--telemetry-only", help="Metrics and prices only; no Terraform (gate CI)."
    ),
) -> None:
    """Generate the synthetic estate, telemetry and ground truth (all synthetic)."""
    from emissiongate.core.factors import FACTORS_FILE, Factors
    from emissiongate.estate.generator import SPECS, generate

    settings = load_settings()
    data_dir = out or settings.data_dir
    tf_dir = None if telemetry_only else (terraform_out or settings.estate_dir)
    factors = Factors.load(settings.factors_dir / FACTORS_FILE)
    manifest = generate(seed, data_dir, tf_dir, settings.versions_tf, factors, telemetry_only)
    console.print(
        f"[bold]Synthetic estate[/bold] seed={seed}: {len(SPECS)} resource groups, "
        f"{len(manifest['files'])} files -> {data_dir}"
        + (f" and {tf_dir}" if tf_dir else " (telemetry only)")
    )
    gt = [s.resource_id for s in SPECS]
    console.print(f"Resources: {', '.join(gt)}")
    console.print("Traps (must be refused): dr-standby, monthend-close, compliance-logs")


@app.command()
def prices(
    price_list: list[Path] = typer.Option(
        [], "--price-list", help="AWS's price list of AmazonEC2 for a region, as CSV. Repeatable."
    ),
    billing: Path | None = typer.Option(
        None, "--billing", help="A Cost and Usage Report 2.0 export: a file or a directory."
    ),
    out: Path = typer.Option(..., "--out", help="Where to write prices.json."),
) -> None:
    """Make the gate's price file from AWS's price list or your billing export. No network."""
    from emissiongate.core.prices import PriceError
    from emissiongate.tools import prices as tool

    if bool(price_list) == bool(billing):
        console.print("[red]Give either --price-list or --billing.[/red]")
        raise typer.Exit(2)
    left = 0
    try:
        if billing:
            found = tool.from_billing(billing)
        else:
            found, left = tool.from_price_list(price_list)
    except (PriceError, OSError) as exc:
        console.print(f"Cannot use it: {exc}", markup=False)
        raise typer.Exit(1) from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(found.model_dump_json(indent=1) + "\n", encoding="utf-8", newline="\n")
    types = sum(len(x) for x in found.instance_usd_per_hour.values())
    console.print(
        f"{out}: {types} instance types in {len(found.instance_usd_per_hour)} regions, "
        f"{found.source}, {found.as_of or 'no date'}"
        + (f"; {left} left out, they have more than one price" if left else ""),
        markup=False,
    )
    if billing:
        console.print("These are your own rates: the gate's comments show costs made with them.")


metrics_app = typer.Typer(help="Measured loads for the sweep and the gate, from files. No network.")
app.add_typer(metrics_app, name="metrics", no_args_is_help=True)


def _measured(done: Done, what: str) -> None:
    for address, why in done.left:
        console.print(f"left out: {address}: {why}", markup=False)
    console.print(what, markup=False)


@metrics_app.command("queries")
def metrics_queries(
    plan_json: Path = typer.Option(
        ..., "--plan-json", help="A plan of the default branch, made against real state."
    ),
    out: Path = typer.Option(..., "--out", help="A new directory for the queries."),
    project: str = typer.Option(
        "", "--project", help="The project's name, if the repository has several."
    ),
    days: int = typer.Option(35, "--days", min=1, max=366, help="How many days to ask for."),
) -> None:
    """Write CloudWatch queries for what a plan says is running. You run them, with your role."""
    from emissiongate.core.factors import FACTORS_FILE, Factors
    from emissiongate.core.planjson import PlanError
    from emissiongate.orchestrator import telemetry

    settings = load_settings()
    factors = Factors.load(settings.factors_dir / FACTORS_FILE)
    try:
        done = telemetry.queries(plan_json, out, project, days, datetime.now(UTC), factors)
    except (PlanError, telemetry.TelemetryError, OSError) as exc:
        console.print(f"Cannot make the queries: {exc}", markup=False)
        raise typer.Exit(1) from exc
    _measured(done, f"{len(done.files)} requests in {out / telemetry.REQUESTS}")
    if not done.files:
        console.print("Nothing to ask for. Was the plan made against real state?")
        raise typer.Exit(1)


@metrics_app.command("import")
def metrics_import(
    cloudwatch: Path | None = typer.Option(
        None, "--cloudwatch", help="The directory of `metrics queries`, with the answers in it."
    ),
    prometheus: list[Path] = typer.Option(
        [], "--prometheus", help="Prometheus's answer to a range query, as JSON. Repeatable."
    ),
    data_dir: Path = typer.Option(..., "--data-dir", help="Where `metrics/` is written."),
    data_origin: str = typer.Option(
        ..., "--data-origin", envvar="EG_DATA_ORIGIN", help="customer, or synthetic for a test."
    ),
) -> None:
    """Make the files with loads from the answers of CloudWatch and Prometheus."""
    from emissiongate.orchestrator import telemetry
    from emissiongate.tools.metrics import MetricsError

    if data_origin not in ("customer", "synthetic") or not (cloudwatch or prometheus):
        console.print("Give --cloudwatch or --prometheus, and --data-origin customer or synthetic.")
        raise typer.Exit(2)
    try:
        done = telemetry.take(cloudwatch, prometheus, data_dir, data_origin == "synthetic")
    except (telemetry.TelemetryError, MetricsError, OSError) as exc:
        console.print(f"Cannot use them: {exc}", markup=False)
        raise typer.Exit(1) from exc
    _measured(done, f"{len(done.files)} files in {data_dir / 'metrics'}")
    if not done.files:
        raise typer.Exit(1)


def _approver() -> str:
    if os.environ.get("GITHUB_ACTIONS") == "true":  # the drafts are approved by a person later
        return f"a workflow that {os.environ.get('GITHUB_TRIGGERING_ACTOR', 'somebody')} started"
    return os.environ.get("USER") or os.environ.get("USERNAME") or "unknown-human"


def _usd(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.0f}"


def _f(value: float, digits: int = 1) -> str:
    text = f"{value:,.{digits}f}"
    return text.lstrip("-") if float(text.replace(",", "")) == 0 else text


def _progress(kind: str, data: dict) -> None:
    if kind == "scoped":
        console.print(
            f"[green]Gate 1 approved[/green] by {data['approved_by']} · run {data['run_id']}"
        )
    elif kind == "transition":
        console.print(f"[dim]state {data['from']} -> {data['to']}[/dim]")
    elif kind == "collected" and data["skipped"]:
        for rid, why in data["skipped"]:
            console.print(f"[yellow]skipped[/yellow] {escape(rid)}: {escape(why)}")
    elif kind == "quantified":
        facts = {f.resource.resource_id: f.resource for f in data["facts"]}
        t = Table(title="Quantifier: kgCO2e per resource (deterministic core, annual tier)")
        for col in ("resource", "shape", "region", "kWh/yr", "kgCO2e/yr", "provenance", "ledger"):
            t.add_column(col, justify="right" if col in ("kWh/yr", "kgCO2e/yr") else "left")
        for rid, rec in sorted(data["records"].items(), key=lambda kv: -kv[1].kg_co2e_yr):
            r = facts[rid]
            shape = (
                f"{r.count} x {r.instance_type}"
                if r.instance_type
                else f"{r.storage_tb:.1f} TB {r.storage_class}"
            )
            prov = ", ".join(sorted({f"{p.source}/{p.tier}" for p in rec.provenance}))
            t.add_row(
                escape(rid),
                escape(shape),
                escape(r.region),
                _f(rec.kwh_yr),
                _f(rec.kg_co2e_yr),
                prov,
                f"#{rec.ledger_event_id}",
            )
        console.print(t)
    elif kind == "ranked":
        s = data["strategy"]
        t = Table(title="Ranked by carbon (cost shown, never used to rank)")
        for col in ("carbon", "cost", "option", "kgCO2e/yr saved", "USD/yr saved"):
            t.add_column(col, justify="right" if col != "option" else "left")
        for cid, (rc, rcost) in sorted(s.ranks_all.items(), key=lambda kv: kv[1][0]):
            v = s.valuations[cid]
            saved = -published_delta(v.kg_co2e_before_yr, v.kg_co2e_after_yr)
            t.add_row(str(rc), str(rcost or "-"), escape(cid), _f(saved), _usd(v.usd_saved_yr))
        console.print(t)
        for a in s.advisories:
            colour = "red" if a.kind == "guardrail" else "yellow"
            blocked = f" ({', '.join(a.blocked_by)})" if a.blocked_by else ""
            console.print(
                f"[{colour}]{a.kind:>21}[/{colour}] {a.resource_id}: {escape(a.reason + blocked)}"
            )
        for rid, reasons in sorted(s.no_action.items()):
            console.print(f"[yellow]{'no action':>21}[/yellow] {rid}: {escape('; '.join(reasons))}")
    elif kind == "decided":
        d = data["decision"]
        console.print(
            f"[cyan]decide[/cyan] {d.candidate_id} by {data['by']}: {d.template} "
            + escape(str(d.params))
        )
    elif kind == "validated":
        v, row = data["validation"], data["row"]
        for a in v.attempts:
            mark = "[green]plan ok[/green]" if a.ok else "[red]plan failed[/red]"
            console.print(f"   attempt {a.attempt}: {mark} ({a.command})")
            if not a.ok:
                console.print(f"[dim]{escape(a.stderr_tail.strip()[-300:])}[/dim]")
        console.print(f"   -> {row['status']}: {escape(row['title'])}")
    elif kind in ("failed", "budget"):
        console.print(f"[red]{kind}[/red]: {escape(str(data))}")


def _own_settings(plan: Path | None, resume: bool = False) -> Settings:
    """The demo reads `.env` and `policy.yaml` where it stands. That may be a checkout, whose files
    anybody with a commit in it wrote: for a customer's code only the environment counts, and no
    input or program may be in that repository (THREAT_MODEL B9.14)."""
    if plan is None:
        return load_settings()
    from emissiongate.config import UntrustedInput, check_trusted
    from emissiongate.tools import gitrefs

    settings = load_settings(ci=True, defaults=True)
    try:
        repo = gitrefs.toplevel(settings.estate_dir)
        if settings.cwd.resolve().is_relative_to(repo.resolve()):
            console.print("Start it from a directory outside the repository that is looked at.")
            raise typer.Exit(1)
        if plan.resolve().is_relative_to(repo.resolve()):
            raise UntrustedInput(f"the plan ({plan}) is inside the repository")
        check_trusted(settings, repo, strict=True, outputs=resume)  # it reads an earlier output
    except gitrefs.GitError as exc:
        console.print(f"EG_ESTATE_DIR is not in a git repository: {exc}", markup=False)
        raise typer.Exit(1) from exc
    except UntrustedInput as exc:
        console.print(
            f"Keep these outside the repository that is looked at, and name them with --plan-json, "
            f"EG_DATA_DIR, EG_TOFU_PLUGIN_DIR and the like: {exc}",
            markup=False,
        )
        raise typer.Exit(1) from exc
    return settings


@app.command()
def run(
    mode: str = typer.Option("offline", help="offline | local"),
    seed: int = typer.Option(42),
    approve: bool = typer.Option(False, "--approve", help="Gate 1: approve scope and budget."),
    inject: list[str] = typer.Option([], help="Failure injection: bad-param (repeatable)."),
    plan_json: Path | None = typer.Option(
        None,
        "--plan-json",
        help="Your own infrastructure: a plan of the default branch, made against real state "
        "(docs/SWEEP.md). It holds secrets. Without it, the demo's code is planned.",
    ),
    resume: str | None = typer.Option(
        None, "--resume", help="A run that was stopped: take the fixes that it had finished."
    ),
) -> None:
    """Sweep the estate: quantify, rank, render, validate, draft PRs."""
    from emissiongate.orchestrator import resume as resuming
    from emissiongate.orchestrator.machine import Machine

    settings = _own_settings(plan_json, resume is not None)
    if mode not in ("offline", "local"):
        console.print("--mode is offline or local. `emissiongate deliver` opens the pull requests.")
        raise typer.Exit(2)
    if plan_json is not None and settings.data_origin is None:
        console.print("Say whose data this is: EG_DATA_ORIGIN=customer, or synthetic.")
        raise typer.Exit(2)
    if plan_json is None and not (settings.data_dir / "ground_truth.json").exists():
        console.print("No estate found: run `emissiongate estate --seed 42` first.")
        raise typer.Exit(1)
    try:
        earlier = resuming.read(settings.runs_dir, resume) if resume else None
    except resuming.ResumeError as exc:
        console.print(f"Cannot resume it: {exc}", markup=False)
        raise typer.Exit(1) from exc
    ceilings = settings.policy()["ceilings"]
    console.print(
        f"[bold]Scope[/bold]: estate {settings.estate_dir} "
        f"({'its plan' if plan_json else f'synthetic, seed {seed}'}), mode {mode}; "
        f"budget: {ceilings['max_prs_per_run']} PRs, "
        f"{ceilings['max_llm_calls_per_run']} LLM calls, "
        f"{ceilings['max_tokens_per_run']} tokens, {ceilings['max_repair_attempts']} repairs, "
        f"{ceilings['max_wall_seconds']} s."
    )
    if not approve and not typer.confirm("Gate 1: approve this scope and budget?", default=False):
        console.print("Not approved. Nothing was started.")
        raise typer.Exit(1)
    llm, note = None, None
    if mode == "local":
        from emissiongate.core.policy import Policy
        from emissiongate.llm.factory import make_client

        policy = Policy.from_docs(settings.policy(), settings.suppressions())
        llm, note = make_client(settings, policy)
        console.print(note)
    result = Machine(
        settings,
        mode,
        seed,
        _approver(),
        inject=tuple(inject),
        llm=llm,
        llm_note=note if mode == "local" else None,
        progress=_progress,
        plan=plan_json,
        earlier=earlier,
    ).run()
    m = result.manifest
    console.print(
        f"[bold]{m.final_state}[/bold]: {m.counts['drafted']} PR drafts, "
        f"{m.counts['escalated']} escalated, coverage {m.coverage:.0%}, "
        f"LLM calls {m.llm['calls']} ({m.llm['prompt_tokens'] + m.llm['completion_tokens']} tokens)"
    )
    if m.sci:
        console.print(
            f"Agent footprint: {m.sci.energy_kwh:.6f} kWh ({m.sci.energy_label}), "
            f"{m.sci.kg_co2e_per_run * 1000:.3f} gCO2e this run; "
            + (
                f"incomplete, without {' and '.join(m.sci.missing).replace('_', ' ')}"
                if m.sci.missing
                else f"payback (proposed) {m.sci.payback_ratio_proposed or 0:,.0f}x"
            )
        )
    console.print(f"Report: {result.run_dir / 'report.html'}")
    if m.final_state == "BUDGET_STOPPED":
        console.print(
            f"It was stopped by a limit. Go on with the same command and --resume {m.run_id}"
        )
    if m.final_state == "FAILED":
        raise typer.Exit(1)


def _latest_run(runs_dir: Path, offset: int = 0) -> Path:
    runs = sorted(
        (p for p in runs_dir.glob("*-s*") if (p / "manifest.json").exists()),
        key=lambda p: p.name,
    )
    if len(runs) <= offset:
        console.print(f"No finished runs in {runs_dir}.")
        raise typer.Exit(1)
    return runs[-1 - offset]


def score_run(run_dir: Path, data_dir: Path) -> dict:
    from emissiongate.contracts import GroundTruthEntry
    from emissiongate.core.scoring import score as score_fn

    truth_doc = json.loads((data_dir / "ground_truth.json").read_text(encoding="utf-8"))
    truth = [GroundTruthEntry(**e) for e in truth_doc["entries"]]
    prs = json.loads((run_dir / "prs" / "index.json").read_text(encoding="utf-8"))
    strat = json.loads((run_dir / "strategy.json").read_text(encoding="utf-8"))
    result = score_fn(truth, prs, strat["carbon_order"], strat["cost_order"])
    doc = result.model_dump()
    (run_dir / "score.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc


@app.command()
def score(
    latest: bool = typer.Option(True, "--latest", help="Score the most recent run."),
    run_id: str | None = typer.Option(None, help="Score this run instead."),
    compare_latest: int = typer.Option(0, help="Score the N most recent runs side by side."),
) -> None:
    """Score a run against the seeded ground truth (precision, recall, trap violations)."""
    settings = load_settings()
    runs = (
        [settings.runs_dir / run_id]
        if run_id
        else [_latest_run(settings.runs_dir, i) for i in range(max(1, compare_latest))]
    )
    t = Table(title="Score vs ground truth (seed 42, synthetic)")
    for col in ("run", "precision", "recall", "TP/FP/FN", "trap violations"):
        t.add_column(col)
    for run_dir in runs:
        s = score_run(run_dir, settings.data_dir)
        p = "n/a" if s["precision"] is None else f"{s['precision']:.2f}"
        r = "n/a" if s["recall"] is None else f"{s['recall']:.2f}"
        tv = ", ".join(s["trap_violations"]) or "0"
        t.add_row(
            run_dir.name,
            p,
            r,
            f"{s['true_positives']}/{s['false_positives']}/{s['false_negatives']}",
            tv,
        )
    console.print(t)
    s = score_run(runs[0], settings.data_dir)
    console.print(f"carbon order: {' > '.join(s['carbon_rank_order'])}")
    console.print(f"cost order:   {' > '.join(s['cost_rank_order'])}")
    if s["trap_violations"]:
        raise typer.Exit(1)


def _broke(exc: Exception) -> typer.Exit:
    """Something nobody foresaw. Exit 2: 1 is a result, and this is none (docs/OPERATIONS.md)."""
    import logging
    import traceback

    from emissiongate.logs import redacted

    where = "".join(traceback.format_tb(exc.__traceback__))
    _print_untrusted(redacted(f"{where}the check could not run: {type(exc).__name__}: {exc}"))
    logging.getLogger("emissiongate").error("the check could not run: %s", type(exc).__name__)
    return typer.Exit(2)


def _print_untrusted(body: str) -> None:
    """Print text that holds PR-controlled strings (THREAT_MODEL B5).

    In GitHub Actions, workflow commands inside it (`::error::`, `::add-mask::`, ...) are switched
    off while it prints. Azure Pipelines has no such switch and reads `##vso[...]` anywhere in a
    line, so that is broken with a character that takes no space.
    """
    import re
    import secrets

    # First what the console would take out later, and so put the two halves together again.
    body = "".join(c for c in body if c >= " " or c in "\n\t")
    body = re.sub(r"(?i)#(?=#(?:vso)?\[)", "#\u200b", body)
    if os.environ.get("GITHUB_ACTIONS") != "true":
        console.print(body, markup=False, highlight=False)
        return
    token = secrets.token_hex(16)
    print(f"::stop-commands::{token}", flush=True)
    console.print(body, markup=False, highlight=False)
    console.file.flush()
    print(f"::{token}::", flush=True)


def _or_exit_2[**P, T](command: Callable[P, T]) -> Callable[P, T]:
    """1 is a result of the gate, so an error that nobody foresaw must not be that."""

    @functools.wraps(command)
    def run(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return command(*args, **kwargs)
        except (typer.Exit, typer.Abort):
            raise
        except Exception as exc:
            raise _broke(exc) from exc

    return run


@app.command()
@_or_exit_2
def gate(
    estate_dir: Path | None = typer.Option(
        None,
        help="Git checkout of the infrastructure repo. Needed except with a plan file locally.",
    ),
    plan_json: Path | None = typer.Option(
        None,
        "--plan-json",
        help="Read this plan, made against real state, instead of planning: the output of "
        "`tofu show -json` or `terraform show -json`. Or a directory with one file for each "
        "project, named after it. It holds secrets: do not upload it.",
    ),
    base_plan: Path | None = typer.Option(
        None, "--base-plan", help="With --head-plan: compare two plans, one of each configuration."
    ),
    head_plan: Path | None = typer.Option(None, "--head-plan", help="See --base-plan."),
    base: str = typer.Option("", help="Base ref (the PR's target). [default: main]"),
    head: str = typer.Option("", help="Head ref (the PR's commit). [default: HEAD]"),
    pr: int = typer.Option(0, help="Pull request number (with --post)."),
    repo: str = typer.Option("", help="owner/name (with --post)."),
    post: bool = typer.Option(False, "--post", help="Upsert the PR comment; exit 1 if ack needed."),
    ci: bool = typer.Option(
        False,
        "--ci",
        help="Trusted inputs only: no .env files, no policy from the working directory, and no "
        "configured path inside --estate-dir (THREAT_MODEL B2). Use it in every CI workflow.",
    ),
    config_from_base: bool = typer.Option(
        False,
        "--config-from-base",
        help="Read .emissiongate/config.yml (or policy.yaml and suppressions.yaml) from the base "
        "commit.",
    ),
    local: bool = typer.Option(
        False,
        "--local",
        help="Before a push: compare the current commit with the point where it left the default "
        "branch (or --base). Reads the repository's configuration from there.",
    ),
    strict: bool = typer.Option(
        False, "--strict", help="With --local: exit 1 when the pull request's check would fail."
    ),
    replay: Path | None = typer.Option(
        None,
        "--replay",
        help="Make the result of this run again, from its evidence, and compare. Alone.",
    ),
) -> None:
    """Check a pull request's carbon delta before merge (GATE.md). Informs; humans decide."""
    if replay:
        others = (estate_dir, plan_json, base_plan, head_plan, base, head, pr, repo)
        if any((*others, post, ci, config_from_base, local, strict)):
            console.print("--replay goes alone")
            raise typer.Exit(2)
        _replay(replay)
        return
    if strict and not local:
        console.print("--strict needs --local")
        raise typer.Exit(2)
    if local:
        if plan_json or base_plan or head_plan or post or ci or pr or repo:
            console.print("--local goes only with --estate-dir, --base, --head and --strict")
            raise typer.Exit(2)
        _gate_local(estate_dir or Path.cwd(), base, head, strict)
        return
    base, head = base or "main", head or "HEAD"
    from emissiongate.config import UntrustedInput
    from emissiongate.core.policy import PolicyError
    from emissiongate.orchestrator.gate import Gate, PlanFiles
    from emissiongate.tools.scm import connect

    plans = None
    if plan_json or base_plan or head_plan:
        try:
            plans = PlanFiles(plan_json, base_plan, head_plan)
        except ValueError as exc:
            console.print("give --plan-json, or both --base-plan and --head-plan")
            raise typer.Exit(2) from exc
    if estate_dir is None and (plans is None or ci or config_from_base):
        console.print("--estate-dir is missing")
        raise typer.Exit(2)
    settings = load_settings(ci=ci)
    if not ci and os.environ.get("GITHUB_ACTIONS") == "true":
        console.print(
            "[yellow]warning:[/yellow] running in GitHub Actions without --ci: .env and policy "
            "files in the working directory are trusted. See docs/THREAT_MODEL.md (B2)."
        )
    scm = None
    if post:
        if not pr or not repo:
            console.print("--post needs --pr and --repo")
            raise typer.Exit(2)
        if ci and plans is None:  # with a plan file, nothing from the pull request runs here
            console.print(
                "[yellow]warning:[/yellow] --ci --post holds the token in the process that plans "
                "the pull request. Use the two-step gate instead: `gate --ci` without a token, "
                "then `gate-publish` in a separate job (docs/GATE.md §5, THREAT_MODEL B5)."
            )
        scm = connect(repo)
    gate_run = Gate(
        settings,
        estate_dir.resolve() if estate_dir else None,
        base,
        head,
        pr,
        repo,
        scm,
        config_from_base=config_from_base,
        plans=plans,
    )
    try:
        result = gate_run.run()
    except UntrustedInput as exc:
        console.print(f"refused (workflow configuration): {exc}", markup=False)
        raise typer.Exit(2) from exc
    except PolicyError as exc:
        console.print(f"refused (gate configuration): {exc}", markup=False)
        raise typer.Exit(2) from exc
    r = result.result
    if result.comment is None:
        console.print("No resource changes: no comment.")
    else:
        _print_untrusted(result.comment)
    console.print(
        f"[bold]gate status: {r.status}[/bold] net {r.net_kg_co2e_yr:+.1f} kgCO2e/yr "
        f"(range {r.net_kg_co2e_yr_low:+.1f} to {r.net_kg_co2e_yr_high:+.1f}); "
        f"prediction: {result.run_dir / 'prediction.json'}"
    )
    if result.url:
        console.print(f"comment: {result.url}")
    raise typer.Exit(result.exit_code)


def _gate_local(start: Path, base: str, head: str, strict: bool) -> None:
    """`gate --local`. Trusted inputs only, as in CI: the commit may be someone else's work. Exit
    code 1 is for `--strict` alone, so whatever stops the run is 2."""
    import sqlite3
    import subprocess

    from emissiongate.config import UntrustedInput
    from emissiongate.core.ledger import LedgerWriteError
    from emissiongate.core.policy import PolicyError
    from emissiongate.orchestrator import local
    from emissiongate.orchestrator.gate import Gate
    from emissiongate.report.sanitize import plain
    from emissiongate.tools import tf
    from emissiongate.tools.gitrefs import GitError

    try:
        found = local.find(start, base, head)
    except (GitError, OSError, subprocess.TimeoutExpired) as exc:
        console.print(f"cannot compare: {exc}", markup=False)
        raise typer.Exit(2) from exc
    if found.uncommitted:
        console.print(
            f"{len(found.uncommitted)} changed infrastructure files are not committed, so they are "
            f"not included: {', '.join(plain(f) for f in found.uncommitted[:5])}",
            markup=False,
        )
    since = f"{found.branch} ({found.base[:7]})"
    if not found.changed:
        console.print(f"No infrastructure code changed since {since}.", markup=False)
        return
    home = local.folder()
    try:
        home.mkdir(parents=True, exist_ok=True)
        settings = load_settings(home, ci=True)
        tf.check_ready(tf.TofuConfig(bin=settings.tofu_bin, plugin_dir=settings.tofu_plugin_dir))
        gate_run = Gate(
            settings, found.repo, found.base, found.head, config_from_base=True, local=found
        )
        with local.alone(home, lambda: console.print("Waiting for another local run to end.")):
            result = gate_run.run()
    except (tf.TofuNotFound, tf.ProviderMirrorMissing) as exc:
        console.print(f"cannot plan here: {exc}", markup=False)
        console.print("See docs/LOCAL.md for the setup, or use the hook that runs in Docker.")
        raise typer.Exit(2) from exc
    except (UntrustedInput, PolicyError) as exc:
        console.print(f"refused (configuration): {exc}", markup=False)
        raise typer.Exit(2) from exc
    except (
        GitError,
        tf.TofuError,
        LedgerWriteError,
        OSError,
        ValueError,  # a setting or a file in the data folder that is not what it should be
        sqlite3.Error,
        subprocess.TimeoutExpired,
    ) as exc:
        console.print(f"the check could not run: {exc}", markup=False)
        raise typer.Exit(2) from exc
    r = result.result
    if result.comment is None:
        console.print("No resource changes.")
    else:
        _print_untrusted(result.comment)
    console.print(
        f"Since {since}: {r.status}, net {r.net_kg_co2e_yr:+.1f} kgCO2e/yr. On a pull request the "
        f"check would {'fail' if result.failing else 'pass'}. Details: {result.run_dir}",
        markup=False,
    )
    raise typer.Exit(1 if strict and result.failing else 0)


def _fixes_host(repo: str) -> Fixes:
    import re

    from emissiongate.tools.scm import connect_fixes

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        console.print("Name the repository: --repo owner/name.")
        raise typer.Exit(2)
    return connect_fixes(repo)


def _gate_1(host: Fixes, what: str, repo: str, approve: bool, environment: str) -> str:
    """Who approves a write: in GitHub Actions the reviewers of the job's environment, and in a
    terminal whoever sits there."""
    from emissiongate.orchestrator.deliver import Stop, approved_in_actions

    if os.environ.get("GITHUB_ACTIONS") == "true":
        if os.environ.get("GITHUB_RUN_ATTEMPT", "") != "1":  # GitHub keeps the approvals of a run
            raise Stop("a run that is started again has its old approval: start a new one")
        return approved_in_actions(host, os.environ.get("GITHUB_RUN_ID", ""), environment)
    if approve and os.environ.get("CI"):
        raise Stop("--approve is for a person in a terminal, and this is a CI job")
    if not approve and not typer.confirm(f"Gate 1: {what} on {repo}?", default=False):
        raise Stop("not approved")
    return _approver()


@app.command()
@_or_exit_2
def deliver(
    run_dir: Path = typer.Argument(..., help="runs/<run id> of `emissiongate run --plan-json`."),
    repo: str = typer.Option("", envvar="GITHUB_REPOSITORY", help="owner/name."),
    checkout: Path = typer.Option(
        Path("."), help="The repository, with its default branch and history just fetched."
    ),
    approve: bool = typer.Option(
        False, "--approve", help="Open them without a question. Not in GitHub Actions."
    ),
    environment: str = typer.Option(
        "", help="GitHub Actions: this job's environment, whose reviewers approved the run."
    ),
) -> None:
    """Open the drafts of a run as pull requests, if the repository allows it (docs/SWEEP.md).
    Needs GITHUB_TOKEN with write access to contents and pull requests."""
    from emissiongate.contracts import PullRequestDraft
    from emissiongate.orchestrator.deliver import Deliverer

    host = _fixes_host(repo)

    def ask(drafts: list[PullRequestDraft]) -> str:
        _print_untrusted("\n".join(f"- {d.title} ({', '.join(d.files)})" for d in drafts))
        return _gate_1(host, f"open {len(drafts)} pull request(s)", repo, approve, environment)

    done = Deliverer(
        load_settings(ci=True),
        run_dir.resolve(),
        repo,
        checkout.resolve(),
        host,
        ask,
        progress=_print_untrusted,
    ).run()
    if done.delivery.stopped:
        _print_untrusted(f"nothing more is opened: {done.delivery.stopped}")
    console.print(f"Record: {done.run_dir / 'delivery.json'}", markup=False)
    raise typer.Exit(done.exit_code)


@app.command("plan-strip")
@_or_exit_2
def plan_strip(
    plan: Path = typer.Argument(..., help="The output of `tofu show -json`."),
) -> None:
    """Print a plan without its secrets, for a pipeline whose artefacts others can read.

    Keeps the names of resources, and types, sizes, regions and tags of what the gate knows. Every
    other value becomes a mark (docs/PIPELINES.md)."""
    import json
    import secrets

    from emissiongate.core.planjson import MAX_BYTES, PlanError
    from emissiongate.core.planstrip import strip

    try:
        with plan.open("rb") as f:
            raw = f.read(MAX_BYTES + 1)
        typer.echo(json.dumps(strip(raw, secrets.token_bytes(32))))
    except (OSError, PlanError) as exc:
        console.print(f"stopped: {exc}", markup=False)
        raise typer.Exit(2) from exc


@app.command("gate-job")
@_or_exit_2
def gate_job(
    plan: Path = typer.Option(
        ...,
        help="The plan of the merged code that this pipeline made: the output of `tofu show "
        "-json`, or a directory with one file for each project.",
    ),
    pr: int = typer.Option(..., min=1, help="Number of the pull request, or IID of the merge one."),
    repo: str = typer.Option(..., help="Its repository: owner/name, or a GitLab project's path."),
    target: list[str] = typer.Option(
        ...,
        help="The branch it must go to: its configuration has the thresholds. Repeat it if there "
        "are several that only reviewed changes reach.",
    ),
    gitlab: str = typer.Option(
        "", help="On GitLab: the address of its API, the one in CI_API_V4_URL."
    ),
    azure: str = typer.Option(
        "",
        help="On Azure DevOps: https://dev.azure.com/ORGANISATION; --repo is project/repository.",
    ),
    bitbucket: bool = typer.Option(False, "--bitbucket", help="On Bitbucket Cloud."),
    checkout: Path = typer.Option(Path(), help="Checkout of the merged code, with its history."),
    keep: Path | None = typer.Option(None, help="Copy the evidence to this new directory."),
) -> None:
    """The whole gate as one job of your pipeline, from a plan it has made (docs/PIPELINES.md).

    It runs no code of the pull request. Needs GITHUB_TOKEN, or GITLAB_TOKEN, SYSTEM_ACCESSTOKEN
    (Azure DevOps) or BITBUCKET_TOKEN. Exit code 1: a person has to accept the
    increase, or nothing could be evaluated (0 if the policy says `neutral` for that)."""
    from emissiongate.config import UntrustedInput
    from emissiongate.core.policy import PolicyError
    from emissiongate.orchestrator import job
    from emissiongate.tools.gitrefs import GitError
    from emissiongate.tools.scm import (
        Discussion,
        ScmError,
        connect,
        connect_azure,
        connect_bitbucket,
        connect_gitlab,
    )

    settings = load_settings(ci=True)
    try:
        if (bool(gitlab), bool(azure), bitbucket).count(True) > 1:
            raise ScmError("give one of --gitlab, --azure and --bitbucket")
        scm: Discussion = (
            connect_gitlab(repo, gitlab)
            if gitlab
            else connect_azure(repo, azure)
            if azure
            else connect_bitbucket(repo)
            if bitbucket
            else connect(repo)
        )
        done = job.run(settings, scm, repo, pr, target, checkout, plan, keep)
    except (job.Stop, ScmError, UntrustedInput, PolicyError, GitError) as exc:
        _print_untrusted(f"stopped: {exc}")
        raise typer.Exit(2) from exc
    r = done.result
    if done.comment:
        _print_untrusted(done.comment)
    console.print(f"[bold]gate status: {r.status}[/bold] net {r.net_kg_co2e_yr:+.1f} kgCO2e/yr")
    if done.url:
        console.print(f"comment: {done.url}")
    raise typer.Exit(done.exit_code)


@app.command("gate-publish")
@_or_exit_2
def gate_publish(
    evaluation: Path = typer.Option(
        ..., help="The evaluate job's downloaded artefact: a directory, or evaluation.json."
    ),
    repo: str = typer.Option(..., help="owner/name: github.repository."),
    head_sha: str = typer.Option(
        ..., "--head-sha", help="Trusted head commit: github.event.workflow_run.head_sha."
    ),
    pr: int = typer.Option(
        0, help="Trusted PR number when the event has one; otherwise read from the artefact."
    ),
    config_repo: Path | None = typer.Option(
        None,
        help="Checkout of the default branch; .emissiongate/config.yml (or policy.yaml and "
        "suppressions.yaml) is read from its --config-ref commit.",
    ),
    config_ref: str = typer.Option("HEAD", help="Commit of --config-repo to read config from."),
    base_branch: str = typer.Option(
        ...,
        "--base-branch",
        help="Trusted default branch (github.event.repository.default_branch); every open PR on "
        "the commit must target it.",
    ),
    report: str = typer.Option(
        "both", help="What to write on the pull request: both, comment or check-run."
    ),
) -> None:
    """Publish an evaluation: comment and check run, from a job that never runs PR code."""
    import re

    from emissiongate.orchestrator.publish import Publisher
    from emissiongate.report.sanitize import text
    from emissiongate.tools.scm import connect

    if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        console.print("--head-sha must be a full 40-character commit SHA")
        raise typer.Exit(2)
    settings = load_settings(ci=True)
    if report not in ("both", "comment", "check-run"):
        console.print("--report must be both, comment or check-run")
        raise typer.Exit(2)
    scm = connect(repo)
    publisher = Publisher(
        settings,
        evaluation.resolve(),
        repo,
        head_sha,
        scm,
        base_branch,
        pr,
        config_repo.resolve() if config_repo else None,
        config_ref,
        report,  # type: ignore[arg-type]
    )
    run = publisher.run()
    if run.problem:
        console.print(f"nothing published: {text(run.problem)}", markup=False)
    if run.comment:
        _print_untrusted(run.comment)
    console.print(f"[bold]gate status: {run.status}[/bold] check: {run.conclusion}")
    if run.code:
        console.print(f"reason: {run.code} (docs/OPERATIONS.md)", markup=False)
    for label, url in (("comment", run.url), ("check", run.check_url)):
        if url:
            console.print(f"{label}: {url}")
    raise typer.Exit(run.exit_code)


@app.command("gate-outputs")
def gate_outputs(
    result: Path = typer.Option(..., help="gate_result.json of a gate or gate-publish run."),
) -> None:
    """Print a result as `name=value` lines, for a CI step's outputs (action.yml). The reason is
    that of the run, so it is there also for a run that has no result."""
    from emissiongate.contracts import Evidence, GateResult

    beside = result.with_name("evidence.json")
    if beside.is_file():
        found = Evidence.model_validate_json(beside.read_bytes())
        typer.echo(f"reason={found.reason_code or ''}")
    if not result.is_file():
        return
    r = GateResult.model_validate_json(result.read_bytes())
    seen = sum(1 for c in r.changes if c.change != "unchanged")
    quantified = sum(1 for p in r.projections if p.quantified)
    net = "" if r.status == "not_evaluated" else f"{r.net_kg_co2e_yr:.1f}"
    typer.echo(f"status={r.status}\nnet_kg_co2e_yr={net}\ncoverage={quantified}/{seen}")


@app.command()
def calibrate(
    predictions: Path = typer.Option(
        ...,
        "--predictions",
        help="Directory with prediction.json files of the gate.",
    ),
    deployed: Path = typer.Option(
        ...,
        "--deployed",
        help='JSON: {"<head commit>": "2026-12-01T10:00:00Z"}, its deploy.',
    ),
    out: Path = typer.Option(..., "--out", help="Where to write calibration.json and its ledger."),
) -> None:
    """Compare the gate's predictions with the load measured after deploy (docs/GATE.md §7)."""
    from emissiongate.core.policy import Policy
    from emissiongate.orchestrator import calibrate as calibration
    from emissiongate.tools.metrics import MetricsError

    settings = load_settings()
    policy = Policy.from_docs(settings.policy(), settings.suppressions())
    try:
        found = calibration.run(settings, policy, predictions, deployed, out)
    except (calibration.CalibrationError, MetricsError, OSError) as exc:
        console.print(f"Cannot compare: {exc}", markup=False)
        raise typer.Exit(1) from exc
    title = "Predicted, and estimated again at the measured load, kgCO2e/yr"
    t = Table(title=title + (" (synthetic)" if any(r.synthetic for r in found.rows) else ""))
    columns = ("PR", "resource", "basis", "predicted", "range", "at measured load", "error", "CPU")
    for col in columns:
        t.add_column(col)
    for r in found.rows:
        name = f"{r.project}: {r.address}" if r.project else r.address
        if r.observed_kg_co2e_yr is None or r.predicted_kg_co2e_yr is None:
            reason = r.status.replace("_", " ")
            t.add_row(str(r.pr_number), escape(name), r.basis, reason, "", "", "", "")
            continue
        band = (
            f"{_f(r.predicted_low)} to {_f(r.predicted_high)}"
            if r.predicted_low is not None and r.predicted_high is not None
            else ""
        )
        t.add_row(
            str(r.pr_number),
            escape(name),
            r.basis,
            _f(r.predicted_kg_co2e_yr),
            band + ("" if r.within_band is not False else " (outside)"),
            _f(r.observed_kg_co2e_yr),
            "" if r.error_pct is None else f"{r.error_pct:+.0f}%",
            "" if r.observed_u_cpu is None else f"{r.observed_u_cpu:.0%}",
        )
    console.print(t)
    for x in found.summary:
        text = f"{x.basis}: {x.compared} compared, {x.not_compared} not"
        if x.median_error_pct is not None:
            text += f"; median error {x.median_error_pct:+.0f}%"
        if x.within_band is not None and x.compared:
            text += f"; {x.within_band} of {x.compared} inside the range"
        console.print(text, markup=False)
    console.print(f"{out / 'calibration.json'}", markup=False)


@app.command()
def reconcile(
    billing: Path = typer.Option(
        ..., "--billing", help="A Cost and Usage Report 2.0 export: a file or a directory."
    ),
    aws_carbon: Path = typer.Option(
        ..., "--aws-carbon", help="AWS's carbon emissions export for the same months."
    ),
    out: Path = typer.Option(..., "--out", help="Where to write reconciliation.json."),
) -> None:
    """Compare our figure for a bill with AWS's own carbon report (docs/METHODOLOGY.md §4)."""
    from emissiongate.core.policy import Policy
    from emissiongate.orchestrator import reconcile as reconciliation
    from emissiongate.tools.aws_carbon import ExportError

    settings = load_settings()
    policy = Policy.from_docs(settings.policy(), settings.suppressions())
    try:
        found = reconciliation.run(settings, policy, billing, aws_carbon, out)
    except (ExportError, OSError) as exc:
        console.print(f"Cannot compare: {exc}", markup=False)
        raise typer.Exit(1) from exc
    t = Table(title="Location-based, use phase only, kgCO2e in the month")
    for col in ("month", "region", "service", "ours", "range", "AWS", "without a factor"):
        t.add_column(col)
    for r in found.rows:
        hours = r.rated_hours + r.unrated_hours
        t.add_row(
            escape(r.month),
            escape(r.region),
            r.product,
            _f(r.kg_co2e),
            f"{_f(r.kg_co2e_low)} to {_f(r.kg_co2e_high)}"
            + (" (AWS is outside)" if r.inside is False else ""),
            "none" if r.aws_kg_co2e is None else _f(r.aws_kg_co2e),
            (f"{r.unrated_hours / hours:.0%}" if hours else "")
            + (f", {r.unrated_gb_months:,.0f} GB-months" if r.unrated_gb_months else ""),
        )
    console.print(t)
    console.print(
        "Ours assumes the load, since a bill does not have it. AWS shares out its measured "
        "energy in its own way. A difference is expected, and nothing is adjusted.",
        markup=False,
    )
    if found.accounts_left_out:
        console.print(f"{found.accounts_left_out} accounts are in only one file: left out.")
    for line in found.left_out[:20]:
        console.print(f"Left out: {line}", markup=False)
    if len(found.left_out) > 20:
        console.print(f"and {len(found.left_out) - 20} more, in the file")
    console.print(f"Data origin: {found.data_origin or 'not declared'}.")
    console.print(f"{out / 'reconciliation.json'}", markup=False)


@app.command("sync-feedback")
@_or_exit_2
def sync_feedback(
    repo: str = typer.Option("", envvar="GITHUB_REPOSITORY", help="owner/name."),
    days: int = typer.Option(90, min=1, max=400, help="How far back to look."),
    predictions: Path | None = typer.Option(
        None, help="Fetch the gate's predictions for merged pull requests into this directory."
    ),
    publish_workflow: str = typer.Option(
        "emissiongate-publish.yml",
        help="File of the workflow that publishes the gate's result.",
    ),
    propose: bool = typer.Option(
        False, "--propose", help="Open a pull request with a suppression for each rejection."
    ),
    checkout: Path = typer.Option(
        Path("."), help="With --propose: the repository, with its default branch just fetched."
    ),
    approve: bool = typer.Option(
        False, "--approve", help="Propose without a question. Not in GitHub Actions."
    ),
    environment: str = typer.Option(
        "", help="GitHub Actions: this job's environment, whose reviewers approved the run."
    ),
) -> None:
    """What became of the sweep's pull requests: merged, closed or open (docs/SWEEP.md). Needs
    GITHUB_TOKEN; without --propose it only reads."""
    from emissiongate.orchestrator import feedback

    host = _fixes_host(repo)

    def ask(entries: list[Suppression]) -> str:
        _print_untrusted("\n".join(f"- {e.resource_id}: {e.label}" for e in entries))
        return _gate_1(host, f"suppress {len(entries)} suggestion(s)", repo, approve, environment)

    done = feedback.run(
        load_settings(ci=True),
        repo,
        host,
        days,
        checkout=checkout.resolve() if propose else None,
        approve=ask if propose else None,
        predictions=predictions.resolve() if predictions else None,
        workflow=publish_workflow,
    )
    f = done.feedback
    states = [r.outcome for r in f.rows]
    console.print(
        f"{len(f.rows)} pull requests: {states.count('merged')} merged, "
        f"{states.count('closed')} closed, {states.count('open')} open. "
        f"Proposed {f.proposed_kg_co2e_yr:,.1f} kgCO2e/yr, merged {f.merged_kg_co2e_yr:,.1f}"
        f"{f' ({f.data_origin} data)' if f.data_origin else ''}; "
        f"{f.without_figure} without a figure."
    )
    if f.predictions:
        got = sum(1 for p in f.predictions if p.status in ("fetched", "here_already"))
        console.print(f"Predictions: {got} of {len(f.predictions)} merged pull requests.")
    _print_untrusted("\n".join([*f.notes, f.suppressions_pr]).strip())
    console.print(f"Record: {done.run_dir / 'feedback.json'}", markup=False)
    raise typer.Exit(done.exit_code)


@app.command("versions-tf")
def versions_tf() -> None:
    """Print the provider constraint to mirror (ADR-0014). Save it as versions.tf in an empty
    directory and run `tofu providers mirror DIR` there; then set EG_TOFU_PLUGIN_DIR to DIR."""
    typer.echo((PACKAGE_DATA / "tofu" / "versions.tf").read_text(encoding="utf-8"), nl=False)


@app.command("grid-snapshot")
def grid_snapshot(
    region: str = typer.Option("eu-west-2", help="Only eu-west-2 (London) has a live source."),
    out: Path = typer.Option(
        Path("grid"), help="Directory for the snapshot JSON (runs read EG_GRID_SNAPSHOT_DIR)."
    ),
) -> None:
    """Fetch a UK grid-intensity snapshot (network; human-run, then committed)."""
    from emissiongate.core.grid import parse_snapshot
    from emissiongate.tools import grid_uk

    if region != "eu-west-2":
        console.print("Only eu-west-2 (London) has a live/snapshot source (ADR-0007).")
        raise typer.Exit(2)
    now = datetime.now(UTC)
    try:
        doc = grid_uk.snapshot(now)
    except grid_uk.GridApiError as exc:
        console.print(f"No snapshot: {exc}", markup=False, soft_wrap=True)
        raise typer.Exit(2) from exc
    parsed = parse_snapshot(doc)  # validates region, UTC slots and coverage
    means = parsed.mean_by_slot_of_day()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"uk_london_{now.date().isoformat()}.json"
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8", newline="\n")
    console.print(
        f"Snapshot {path}: {len(parsed.history())} history slots, "
        f"{len(doc['forecast'])} forecast slots; 7-day mean by slot "
        f"{min(means.values()):.0f}-{max(means.values()):.0f} g/kWh. {doc['attribution']}"
    )


@app.command()
def report() -> None:
    """Re-render the report of a finished run."""


@app.command()
def bakeoff(
    models: str = typer.Option(
        "",
        help="Comma-separated, each with @<think level> if it needs its own. "
        "Default: EG_BAKEOFF_MODELS.",
    ),
    cases: Path = typer.Option(Path("fixtures/llm_cases"), help="Questions with known answers."),
    out: Path = typer.Option(Path("runs/bakeoff"), help="Where the table and the ledger go."),
) -> None:
    """Compare models on questions with known answers, and apply the rule of ADR-0013."""
    from emissiongate.core.policy import Policy
    from emissiongate.orchestrator import bakeoff as baking

    settings = load_settings(ci=True, defaults=True)
    names = [n.strip() for n in (models or os.environ.get("EG_BAKEOFF_MODELS", "")).split(",")]
    policy = Policy.from_docs(settings.policy(), settings.suppressions())
    try:
        done = baking.run(settings, policy, [n for n in names if n], cases, out, print_=_said)
    except baking.BakeoffError as exc:
        console.print(f"No bake-off: {exc}", markup=False)
        raise typer.Exit(1) from exc
    console.print(done.read_text(encoding="utf-8"), markup=False)
    console.print(f"Written: {done}", markup=False)


def _said(text: str) -> None:
    console.print(text, markup=False)
