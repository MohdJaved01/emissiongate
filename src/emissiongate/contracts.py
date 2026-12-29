"""Interface between every component. Source of truth: docs/DATA_CONTRACTS.md (copied verbatim)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, FailFast, Field, model_validator

Share = Annotated[float, Field(ge=0, le=1)]


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


# ---------- provenance ----------

GridTier = Literal["live", "snapshot", "annual"]
DataOrigin = Literal["synthetic", "customer"]
# Where prices are from: AWS's public list, the customer's own bill, or the demo (ADR-0043).
PriceSource = Literal["aws-price-list", "billing", "synthetic"]


class Provenance(Frozen):
    source: str  # "ccf@f584c54", "uk-carbon-intensity-api", "fixture:uk_london_2026-09-28"
    version: str
    tier: GridTier | Literal["vendored", "measured", "estimated", "synthetic"]
    retrieved_at: datetime | None = None


# ---------- inventory ----------

ResourceKind = Literal["ec2_asg", "ec2", "rds", "ebs", "s3", "batch"]


class Resource(Frozen):
    resource_id: str  # its name in the code, with `-` for `_`
    kind: ResourceKind
    region: str
    instance_type: str | None = None
    count: int = 1  # instances in an ASG / fleet
    storage_tb: float | None = None
    storage_class: str | None = None  # "gp3", "STANDARD", "GLACIER_IR"
    attached: bool | None = None  # EBS only
    tags: dict[str, str]
    tf_file: str | None = None  # relative to estate root
    tf_address: str | None = None  # "aws_autoscaling_group.gpu_inference"
    schedule_expression: str | None = None  # batch only, "cron(0 2 * * ? *)"


class Utilisation(Frozen):
    resource_id: str
    window_days: int
    datapoints: int
    cpu_avg: float | None = None  # 0..1
    cpu_p95: float | None = None
    gpu_avg: float | None = None
    active_hour_share: float | None = None  # share of hours above idle threshold
    # Hour-of-week activity, Monday 00:00 first, in the time zone that the caller asked for.
    active_mask_168: list[bool] | None = None
    mask_instances: int | None = None  # how many run in those hours; None if that varies
    sufficient: bool
    reason: str | None = None
    running_hour_share: float | None = None  # share of window hours with instances running
    cpu_avg_off_mask: float | None = None  # mean CPU outside the active mask (schedule saving)
    gpu_avg_off_mask: float | None = None
    weekly_regularity: float | None = None  # share of weeks whose activity matches the mask
    mask_coverage: float | None = None  # share of active hours inside the mask


# ---------- quantification ----------


class EnergyBreakdown(Frozen):
    cpu_watts: float
    gpu_watts: float
    memory_watts: float
    storage_kwh_yr: float = 0.0
    network_kwh_yr: float = 0.0


class EmissionRecord(Frozen):
    resource_id: str
    kwh_yr: float
    kg_co2e_yr: float
    g_per_kwh: float
    pue: float
    breakdown: EnergyBreakdown
    provenance: list[Provenance]
    ledger_event_id: int


# ---------- strategy ----------

Intervention = Literal["rightsize", "schedule", "graviton", "storage_tier", "time_shift"]
AdvisoryKind = Literal[
    "region_shift",
    "decommission",
    "guardrail",
    "below_threshold",
    "insufficient_evidence",
    "by_hand",  # worth it, but the sweep cannot edit its code (ADR-0069)
]


class ParamOption(Frozen):
    name: str  # "target_instance_type"
    allowed: list[str]  # always strings; the renderer parses them


class Candidate(Frozen):
    candidate_id: str  # f"{resource_id}:{intervention}"
    resource_id: str
    intervention: Intervention
    options: list[ParamOption]  # what the decision may choose from
    default_params: dict[str, str]  # the rule-based choice (offline mode uses this)
    kg_co2e_saved_yr: float
    kwh_saved_yr: float
    usd_saved_yr: float | None  # None: a price is not known
    rank_carbon: int
    rank_cost: int | None  # None: its cost is not known
    confidence: Literal["high", "medium", "low"]


class Advisory(Frozen):
    resource_id: str
    kind: AdvisoryKind
    reason: str
    blocked_by: list[str] = Field(default_factory=list)  # e.g. ["tag:Role=DR"]
    kg_co2e_saved_yr: float | None = None


# ---------- LLM-facing (no numeric carbon/energy/cost fields, by rule) ----------


class ScanPlan(Frozen):
    order: list[ResourceKind]
    deep_metrics_for: list[ResourceKind]
    rationale: str = Field(max_length=400)


class Classification(Frozen):
    resource_id: str
    label: Literal["waste", "not_waste", "unsure"]
    rationale: str = Field(max_length=400)


class PatchDecision(Frozen):
    candidate_id: str
    template: Intervention
    params: dict[str, str]  # keys must match Candidate.options names; values must be in allowed
    rationale: str = Field(max_length=400)


class Narrative(Frozen):
    summary: str = Field(max_length=600)  # prose only; numbers are re-inserted by template
    risks: list[str] = Field(max_length=5)


# ---------- validation and delivery ----------


class PlanResult(Frozen):
    ok: bool
    command: str
    exit_code: int
    stderr_tail: str = ""  # last 4 KB
    attempt: int


class PullRequestDraft(Frozen):
    candidate_id: str
    branch: str  # "emissiongate/<candidate_id>"
    title: str
    body_md: str
    files: dict[str, str]  # path -> full new content
    labels: list[str]
    status: Literal["drafted", "opened", "escalated", "skipped_duplicate"]
    url: str | None = None
    base: dict[str, str] = Field(default_factory=dict)  # path -> git's name of what it replaces
    addresses: list[str] = Field(default_factory=list)  # what a suppression of it may name
    measured_from: AwareDatetime | None = None  # the first hour of its loads; None: storage
    kg_co2e_saved_yr: float | None = None  # as published in the body
    ledger_event_id: int | None = None  # of that figure


class Delivered(Frozen):
    """What became of one draft."""

    candidate_id: str
    branch: str
    outcome: Literal["opened", "skipped", "failed"]
    reason: str = ""
    number: int | None = None
    url: str = ""
    kg_co2e_saved_yr: float | None = None  # proposed, never "saved": nobody merged it yet
    ledger_event_id: int | None = None  # of the sweep, for that figure


class Delivery(Frozen):
    """runs/<run_id>/delivery.json: what became of the drafts of one sweep (ADR-0068)."""

    schema_version: Literal[1] = 1
    run_id: str
    created_at: datetime
    sweep_run_id: str
    sweep_evidence_sha256: str
    data_origin: DataOrigin | None  # None: the run could not be read
    repo: str
    base_sha: str = ""  # the commit of the default branch that they are on
    approved_by: str = ""
    stopped: str = ""  # why nothing was opened
    drafts: list[Delivered] = Field(default_factory=list)


class FeedbackRow(Frozen):
    """One pull request of the sweep, as the code host has it now."""

    number: int
    url: str
    branch: str
    outcome: Literal["open", "merged", "closed"]
    label: Literal["eg/false-positive", "eg/needs-context", "eg/wrong-fix"] | None = None
    directory: str = ""
    address: str = ""  # "": its text was changed, so it is not certain what it is about
    intervention: Intervention | None = None
    created_at: datetime
    closed_at: datetime | None = None
    kg_co2e_saved_yr: float | None = None  # from the record of `deliver`; None: that is not here
    data_origin: DataOrigin | None = None  # of the figure, and the run and event that it is from
    sweep_run_id: str = ""
    ledger_event_id: int | None = None


class PredictionRow(Frozen):
    """Whether the gate's prediction for a merged pull request could be fetched."""

    pr_number: int
    head_sha: str
    status: Literal["fetched", "here_already", "no_prediction", "prediction_expired", "unusable"]
    reason: str = ""


class Feedback(Frozen):
    """runs/<run_id>/feedback.json: what became of what was proposed (ADR-0068). Proposed and
    merged are apart, and neither is a measured saving."""

    schema_version: Literal[1] = 1
    run_id: str
    created_at: datetime
    repo: str
    data_origin: DataOrigin | None = None  # of the two sums; None: no row has a figure
    rows: list[FeedbackRow]
    proposed_kg_co2e_yr: float  # of the rows that have a figure
    merged_kg_co2e_yr: float
    without_figure: int
    predictions: list[PredictionRow] = Field(default_factory=list)
    suppressions_pr: str = ""  # its address, if one was opened
    notes: list[str] = Field(default_factory=list)


# ---------- ledger ----------

EventKind = Literal[
    "transition", "tool_call", "llm_call", "decision", "fallback", "error", "human_gate", "budget"
]


class LedgerEvent(Frozen):
    run_id: str
    seq: int
    ts: datetime
    state: str
    agent: str | None = None
    kind: EventKind
    tool: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    duration_ms: int | None = None
    attempt: int | None = None
    payload_sha256: str | None = None
    detail: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


# ---------- run outputs ----------


class SciResult(Frozen):
    energy_kwh: float
    energy_label: Literal["measured", "estimated"]
    tracking_method: str  # from codecarbon
    grid_g_per_kwh: float
    grid_source: str
    embodied_kg_co2e: float | None  # None = not declared
    kg_co2e_per_run: float
    kg_co2e_per_accepted_recommendation: float | None
    payback_ratio_merged: float | None
    payback_ratio_proposed: float | None
    # What E is without: a model on another machine, or the stopped run whose fixes were taken.
    missing: list[Literal["inference", "earlier_run"]] = Field(default_factory=list)


class CodeRef(Frozen):
    """The code a run is of: `directory` of `commit`, from the top of its repository."""

    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    directory: str = ""


class RunManifest(Frozen):
    run_id: str
    mode: Literal["offline", "local", "live"]
    data_origin: DataOrigin
    price_source: PriceSource | None = None  # None: there was no file with prices
    price_as_of: str = ""
    code: CodeRef | None = None  # None: the demo's, which is in no repository
    policy_sha256: str = ""  # of the guardrails and thresholds in force
    notes: list[str] = Field(default_factory=list)
    seed: int  # of the demo's estate
    started_at: datetime
    finished_at: datetime | None
    final_state: Literal["DONE", "BUDGET_STOPPED", "FAILED"] | None
    approved_by: str
    coverage: float  # resources quantified / resources in scope
    counts: dict[str, int]  # candidates, advisories, drafted, opened, escalated, blocked
    llm: dict[str, int]  # calls, prompt_tokens, completion_tokens, fallbacks
    repair_attempts: int
    first_attempt_plan_success: float | None
    factors_version: str
    methodology_version: str
    models: dict[str, str]  # {"small": "gpt-oss:20b@low", "large": "gpt-oss:20b@medium"}
    tofu_version: str | None
    sci: SciResult | None


# ---------- PR gate (docs/GATE.md) ----------

UtilisationBasis = Literal["observed", "observed_projected", "assumed"]


def in_project(project: str, address: str) -> str:
    """One name for a resource of one of several projects: two may have the same address."""
    return f"{project}\n{address}" if project else address


class ResourceChange(Frozen):
    address: str  # "aws_autoscaling_group.legacy_worker"
    project: str = ""  # its project's name, when the result has several (GateResult.projects)
    change: Literal["added", "removed", "changed", "unchanged"]
    carbon_relevant: bool
    before: dict[str, str] = Field(
        default_factory=dict
    )  # instance_type, desired_capacity, region, ...
    after: dict[str, str] = Field(default_factory=dict)


class Projection(Frozen):
    address: str
    project: str = ""
    basis: UtilisationBasis
    kg_co2e_yr_before: float
    kg_co2e_yr_after: float  # central value
    kg_co2e_yr_after_low: float | None = None  # assumed basis only
    kg_co2e_yr_after_high: float | None = None
    kg_co2e_yr_before_low: float | None = None  # assumed basis only (same band as after)
    kg_co2e_yr_before_high: float | None = None
    # Range of the change, where it is not the difference of the two above: one of several types may
    # run on each side (core/fleet.py).
    kg_co2e_yr_delta_low: float | None = None
    kg_co2e_yr_delta_high: float | None = None
    # The change with the other published values: processors the type may run on, and a second
    # source for the grid (core/uncertainty.py). None if it was not quantified.
    kg_co2e_yr_factors_low: float | None = None
    kg_co2e_yr_factors_high: float | None = None
    kwh_yr_delta: float
    usd_yr_delta: float | None  # None: a price is missing, so the cost is unknown
    provenance: list[Provenance]
    quantified: bool = True
    reason: str | None = None  # why not quantified
    # Its `Environment` tags, before and after. Not known: a tag is missing or unclear, and every
    # rule for an environment covers it (core/approval.py).
    environments: list[str] = Field(default_factory=list)
    environments_known: bool = False


class RuleExceeded(Frozen):
    """A policy rule whose own threshold is reached (ADR-0047)."""

    rule: str
    net_kg_co2e_yr: float  # of what it covers
    threshold_kg_co2e_yr: float


class GateSuggestion(Frozen):
    address: str
    project: str = ""
    template: Intervention
    params: dict[str, str]
    kg_co2e_yr_delta_vs_head: float
    plan_ok: bool
    diff: str  # unified diff against head, shown in the comment
    basis: UtilisationBasis = "observed"
    kg_co2e_yr_delta_low: float | None = None  # assumed basis only
    kg_co2e_yr_delta_high: float | None = None
    kg_co2e_yr_factors_low: float | None = None  # as in Projection
    kg_co2e_yr_factors_high: float | None = None
    ledger_event_id: int | None = None


# Where the gate's plans came from: made by the gate offline, or by the customer's plan job, either
# one against real state or one for each side (ADR-0031).
PlanSource = Literal["sandbox", "plan-json", "plan-pair"]


# Why something was not evaluated, for programs: the sentence beside it can change, these only like
# an exit code (ADR-0060, docs/OPERATIONS.md).
NotEvaluated = Literal[
    "plan_failed",  # OpenTofu does not plan it
    "plan_unusable",  # a given plan file is refused
    "plan_missing",  # a project changed, and there is no plan that is certainly its own
    "unsafe_configuration",  # not planned, because of what is in the code
    "no_configuration",  # a listed project has none
    "unlisted_change",  # changed code that belongs to no listed project
    "too_many_projects",
    "not_mergeable",  # conflicts, or a checkout without the whole history
    "ceiling",  # a budget of the policy
    "low_coverage",  # fewer figures than the policy asks for
    "nothing_quantifiable",
    "several",  # projects, for different reasons
]
# Why a run has no result, or did not reach the pull request.
Refused = Literal[
    "configuration_refused",
    "untrusted_input",
    "evaluation_unusable",
    "workflow_untrusted",
    "head_moved",
    "platform_unavailable",
    "check_not_written",
    "comment_not_written",
]


class ProjectResult(Frozen):
    """One root module of several that a pull request changes (GATE §3c)."""

    name: str
    dir: str = ""  # from the top of the repository; "" for the top, or a plan made elsewhere
    workspace: str | None = None
    reason: str | None = None  # why it was not evaluated; None if it was
    reason_code: NotEvaluated | None = None


class GateResult(Frozen):
    pr_number: int
    base_sha: str
    head_sha: str
    status: Literal["pass", "pass_with_warning", "ack_required", "accepted", "not_evaluated"]
    net_kg_co2e_yr: float
    net_kg_co2e_yr_low: float
    net_kg_co2e_yr_high: float
    reason_code: NotEvaluated | None = None  # also if only a part was not evaluated
    # An evaluation is untrusted: after the first wrong entry of a list the rest is not looked at.
    changes: Annotated[list[ResourceChange], FailFast()]
    projections: Annotated[list[Projection], FailFast()]
    suggestions: Annotated[list[GateSuggestion], FailFast()]
    projects: Annotated[list[ProjectResult], FailFast()] = Field(
        default_factory=list
    )  # empty: one, without a name
    accepted_by: str | None = None
    accepted_reason: str | None = None
    accepted_how: Literal["approval", "break_glass"] | None = None
    not_accepted: Annotated[list[str], FailFast()] = Field(
        default_factory=list
    )  # why someone's acceptance does not count
    exceeded: Annotated[list[RuleExceeded], FailFast()] = Field(
        default_factory=list
    )  # rules that ask for an acceptance
    ledger_run_id: str
    projection_event_id: int | None = None  # ledger event holding every projection
    data_origin: DataOrigin | None = None  # EG_DATA_ORIGIN; None: not declared (invariant 12)
    plan_source: PlanSource = "sandbox"
    methodology_version: str = Field(default="", max_length=20)  # core/methodology.py
    price_source: PriceSource | None = None  # None: there was no file with prices
    price_as_of: str = Field(default="", pattern=r"^([0-9]{4}-[0-9]{2}-[0-9]{2})?$")
    # The loads assumed figures were made with: publish's own configuration may differ by now.
    assumed_band: tuple[Share, Share] | None = None
    assumed_gpu: Share | None = None


class SourceBlock(Frozen):
    """Where a resource is written, for an annotation. Untrusted when it comes from an evaluation:
    it only ever selects a line the platform itself says the pull request adds."""

    path: str = Field(max_length=4096)
    start: int = Field(ge=1)
    end: int = Field(ge=1)


class GateEvaluation(Frozen):
    """runs/<run_id>/evaluation.json — the only input the privileged publish step reads from the
    unprivileged evaluate step (THREAT_MODEL B5). Untrusted there: size-capped, schema-validated
    with extra fields refused, bound to the trusted head SHA and repository, and re-rendered."""

    schema_version: Literal[1] = 1
    repo: str  # "owner/name", or "local"
    result: GateResult  # status before acknowledgement: never "accepted"
    reason: str | None = None  # why not evaluated
    notes: Annotated[list[str], FailFast()] = Field(default_factory=list)
    comment: bool  # False only when the plan had no resource changes at all
    sources: dict[str, Annotated[list[SourceBlock], FailFast()]] = Field(
        default_factory=dict
    )  # by `in_project`
    runtime_s: float
    energy_wh: float | None = None
    energy_label: Literal["measured", "estimated"] | None = None


class NodeGroup(Frozen):
    """Nodes that run one of these types, or a mix (core/fleet.py)."""

    role: str = ""
    options: list[tuple[str, int]]  # (type, how many of it)


class Side(Frozen):
    """What a figure needs to know of a resource, before or after a change. Never its tags."""

    region: str
    instance_type: str | None = None
    count: int = 1
    copies: int = 1
    hours_per_year: float = 8760.0
    nodes: list[NodeGroup] = Field(default_factory=list)
    storage_gb: float | None = None
    storage_type: str | None = None


class Load(Frozen):
    """A measured load, 0 to 1."""

    cpu: float
    gpu: float | None = None
    cpu_p95: float | None = None


class Fact(Frozen):
    """What one projection was made from (core/figures.py). With the policy, the prices and the
    factors of the same version it gives the same figure again (ADR-0053)."""

    address: str
    project: str = ""
    kind: Literal["compute", "storage"]
    missing: list[str] = Field(default_factory=list)  # what the plan did not say: no figure
    before: Side | None = None
    after: Side | None = None
    observed: Load | None = None
    environments: list[str] = Field(default_factory=list)
    environments_known: bool = False


class SavingFact(Frozen):
    """What a suggestion's figure was made from: the pull request's state and the suggested one."""

    ledger_event_id: int
    address: str
    project: str = ""
    before: Side
    after: Side
    cpu_before: float
    cpu_after: float
    gpu: float | None


Platform = Literal["github", "gitlab", "azure", "bitbucket"]


class RunInputs(Frozen):
    """runs/<run_id>/inputs.json — what a result was made from, for `gate --replay` and the
    evidence. Never the plan, which holds secrets."""

    schema_version: Literal[1] = 1
    policy: dict  # in force: the package's, the organisation's and the repository's
    suppressions: dict
    policy_source: str
    suppressions_source: str
    factors_version: str
    factors_sha256: str
    methodology_version: str
    data_origin: DataOrigin | None = None
    prices: dict | None = None  # only the prices that a figure used (core/prices.py)
    facts: list[Fact] = Field(default_factory=list)
    savings: list[SavingFact] = Field(default_factory=list)
    reason: str | None = None  # why it was not evaluated, before the policy was asked
    platform: Platform = "github"  # whose words the comment uses


Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class Engine(Frozen):
    """What made a result: with the image's digest, the same engine can be had again."""

    version: str
    image: str | None = None  # "name@sha256:...", or the ID of one built on the runner
    methodology_version: str
    factors_version: str | None = None  # None: the run ended before they were read
    factors_sha256: Sha256 | None = None


class EvidenceInput(Frozen):
    """Something the run read and does not keep, by its hash."""

    read_by: str  # the ledger's name of the tool: "plan.read"
    name: str = ""  # which one, where there are several
    sha256: Sha256


class EvidenceFile(Frozen):
    path: str = Field(max_length=300)  # below the run's directory, with `/`
    sha256: Sha256
    bytes: int = Field(ge=0)


class Evidence(Frozen):
    """runs/<run_id>/evidence.json — the list of all a run leaves, written last (ADR-0052). Whoever
    signs this one file has signed the ledger, the result and everything beside them."""

    schema_version: Literal[1] = 1
    kind: Literal["evaluate", "publish", "sweep", "delivery", "feedback", "calibrate", "reconcile"]
    run_id: str
    created_at: datetime
    status: str
    reason_code: NotEvaluated | Refused | None = None
    repo: str = ""
    pr_number: int = 0
    head_sha: str = ""
    engine: Engine
    inputs: list[EvidenceInput]
    ledger_events: int
    ledger_head: Sha256  # the hash of the ledger's last row
    files: list[EvidenceFile]
    # Of a copy without names (`evidence pseudonymise`): the hash of the evidence.json it is of.
    pseudonymised_from: Sha256 | None = None
    without_evaluation: str | None = None  # why such a copy does not have it


class Totals(Frozen):
    """A sum over pull requests or suggestions, with its range: assumed loads always have one."""

    count: int
    kg_co2e_yr: float
    kg_co2e_yr_low: float
    kg_co2e_yr_high: float


class PilotSummary(Frozen):
    """What a period with the gate came to (core/pilot.py, `evidence summary`). Numbers only: no
    name of a person, a repository or a resource, so that it can be shown to others."""

    schema_version: Literal[1] = 1
    first_run: datetime
    last_run: datetime
    runs: int
    runs_sha256: Sha256  # of the sorted hashes of the runs' evidence.json, one on a line
    repositories: int
    data_origin: DataOrigin | None
    methodology_versions: list[str]  # more than one: the sums mix results that differ by it
    factors_versions: list[str]
    grid_tiers: list[str]
    reasons: dict[str, int]  # runs without a result, or with a part of one, by code
    seconds_p50: float | None  # of the evaluation
    seconds_p95: float | None
    pull_requests: int
    last_status: dict[str, int]  # pull requests by their last result; `no_result`
    needed_acknowledgement: int
    accepted: int
    break_glass: int
    resources_measurable: int  # changed, and of a kind the gate can measure
    resources_quantified: int
    resources_not_assessed: int
    with_suggestions: int
    with_suggestions_taken: int
    proposed_increases: Totals  # the last result of every pull request, merged or not
    proposed_decreases: Totals
    suggestions_offered: Totals  # the best one for each resource
    suggestions_taken: Totals  # those that the last result has
    # What was merged; None if that was not given. Never to be added to the proposed figures.
    merged: int | None
    merged_without_result: int | None  # the merged commit has none
    merged_open: int | None  # merged with ack_required or not_evaluated
    merged_increases: Totals | None
    merged_decreases: Totals | None
    merged_suggestions: Totals | None


class PredictedMachine(Frozen):
    """What a projection is of, so that it can be compared after deploy."""

    address: str
    project: str = ""
    instance_type: str
    count: int  # with its standby
    copies: int = 1  # a series counts the database once, whatever stands by
    region: str
    hours_per_year: float  # per instance
    telemetry: str  # the name of its file with metrics; "": only one named by its address has them


class GatePrediction(Frozen):
    """runs/<run_id>/prediction.json — kept as the artefact emissiongate-gate-<PR> (GATE §7)."""

    repo: str  # "owner/name"
    pr_number: int
    head_sha: str  # the commit predicted; the merge SHA may differ (squash/rebase)
    base_sha: str
    created_at: datetime
    factor_version: str
    methodology_version: str = ""
    projections: list[Projection]  # assumed rows carry low/high
    machines: list[PredictedMachine] = Field(default_factory=list)


CalibrationStatus = Literal[
    "ok",
    "not_deployed",  # nobody said when this commit was deployed
    "no_telemetry",
    "unusable_telemetry",  # it does not fit, or has no load of the GPU
    "not_comparable",  # a volume, several types, or a resource whose telemetry has no sure name
    "insufficient_data",
    "other_version",  # predicted with other factors or rules: the difference would be of those
    "prediction_expired",
    "no_prediction",
]


class CalibrationRow(Frozen):
    pr_number: int
    head_sha: str
    address: str
    project: str = ""
    basis: UtilisationBasis
    status: CalibrationStatus
    predicted_kg_co2e_yr: float | None = None  # of the resource as it is after the pull request
    predicted_low: float | None = None
    predicted_high: float | None = None
    observed_kg_co2e_yr: float | None = None  # at the measured load and number of instances
    observed_u_cpu: float | None = None
    observed_instances: float | None = None  # mean over the hours, with its standby
    datapoints: int = 0
    within_band: bool | None = None  # assumed basis only
    error_pct: float | None = None  # (observed - predicted) / predicted × 100
    synthetic: bool  # True on the demo estate: proves the loop, not the default


class CalibrationSummary(Frozen):
    basis: UtilisationBasis
    compared: int
    not_compared: int
    within_band: int | None = None  # assumed basis only
    median_error_pct: float | None = None
    median_abs_error_pct: float | None = None
    median_u_cpu: float | None = None


class Calibration(Frozen):
    created_at: datetime
    factor_version: str
    methodology_version: str
    tier: Literal["annual"] = "annual"  # of the grid intensity
    ledger_run_id: str
    ledger_event_id: int | None = None
    rows: list[CalibrationRow]
    summary: list[CalibrationSummary]


class ReconciliationRow(Frozen):
    """Our figure for what the bill lists, beside AWS's own, for one month (METHODOLOGY §4)."""

    month: str  # "2026-11"
    region: str
    product: Literal["AmazonEC2", "AmazonRDS"]
    kg_co2e: float  # at the assumed load: a bill does not say how busy a machine was
    kg_co2e_low: float
    kg_co2e_high: float
    aws_kg_co2e: float | None  # location-based Scope 2; None: AWS reports nothing for it
    rated_hours: float
    unrated_hours: float  # of instance types without a coefficient: not in our figure
    unrated_gb_months: float = 0.0  # of volume types without one
    inside: bool | None = None  # AWS's figure is in our range


class Reconciliation(Frozen):
    created_at: datetime
    factor_version: str
    methodology_version: str
    tier: Literal["annual"] = "annual"  # of our grid intensity
    basis: Literal["assumed"] = "assumed"  # our load
    data_origin: DataOrigin | None = None  # EG_DATA_ORIGIN; None: not declared (invariant 12)
    aws_model_versions: list[str]
    ledger_run_id: str
    ledger_event_id: int | None = None
    accounts_compared: int
    accounts_left_out: int  # in only one of the two files
    left_out: list[str]  # months, regions and services on one side only, with the reason
    rows: list[ReconciliationRow]


# ---------- metrics from CloudWatch (ADR-0069) ----------


class MetricQuery(Frozen):
    """What one query is for. What AWS calls the resource is only in the request."""

    address: str
    series: str  # "cpu", "gpu", "running", or "stored:<S3 storage type>"
    instance: int = Field(0, ge=0)  # which of the resource's instances


class MetricsIndex(Frozen):
    """index.json beside the requests that `emissiongate metrics queries` writes."""

    schema_version: Literal[1] = 1
    project: str = ""
    start: AwareDatetime
    end: AwareDatetime
    queries: dict[str, MetricQuery]  # by the id of the query


# ---------- model bake-off (ADR-0013) ----------


class LlmLoad(Frozen):
    """What a prompt says about the load of a resource."""

    cpu_avg: float | None = None
    cpu_p95: float | None = None
    gpu_avg: float | None = None
    active_hour_share: float | None = None
    weekly_regularity: float | None = None


class LlmCase(Frozen):
    """A question with known answers: fixtures/llm_cases/*.json."""

    synthetic: Literal[True]
    call: Literal["decide_patch", "repair_params", "narrative"]
    resource: Resource
    load: LlmLoad = LlmLoad()
    intervention: Intervention
    options: list[ParamOption] = Field(min_length=1)
    tried: dict[str, str] = Field(default_factory=dict)  # repair: what did not pass
    plan_error: str = ""  # repair: what OpenTofu said
    accepted: dict[str, list[str]] = Field(default_factory=dict)  # which values are right

    @model_validator(mode="after")
    def _answerable(self) -> LlmCase:
        allowed = {o.name: set(o.allowed) for o in self.options}
        if self.call == "narrative":
            if self.accepted:
                raise ValueError("a narrative has no accepted values: it must have no figure")
        elif set(self.accepted) != set(allowed) or any(
            not v or not set(v) <= allowed[k] for k, v in self.accepted.items()
        ):
            raise ValueError("accepted: some of the allowed values, for each option")
        if (self.call == "repair_params") != bool(self.tried and self.plan_error):
            raise ValueError("tried and plan_error belong to a repair")
        return self


class BakeoffRow(Frozen):
    model: str  # "gpt-oss:20b"
    think: str  # "low/medium" (narrative/decisions), or "off"
    cases: int
    schema_valid_first_try: float  # 0..1
    schema_valid_after_reask: float
    decision_agreement: float  # share of cases whose answer is in the accepted set
    prompt_tokens: int
    completion_tokens: int  # includes thinking tokens
    median_latency_ms: int
    energy_kwh: float | None  # of all cases together. None: not known, as with a hosted model
    energy_label: Literal["measured", "estimated"] | None


# ---------- ground truth (generator output, scoring input) ----------


class GroundTruthEntry(Frozen):
    resource_id: str
    expected: Literal["act", "refuse", "refuse_or_tier", "advisory"]
    accepted_interventions: list[Intervention] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)  # e.g. ["expiration", "deletion"]
    trap: bool
    note: str


class Score(Frozen):
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None
    trap_violations: list[str]
    carbon_rank_order: list[str]
    cost_rank_order: list[str]
