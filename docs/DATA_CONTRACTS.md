# Data contracts

These models are the interface between every component. Milestone M1 copies this block into
`src/emissiongate/contracts.py` verbatim, then tests it. Change the contracts here first, then the code.

Rules: every model is frozen; units are in field names; money is synthetic; no LLM-facing model has a
numeric carbon, energy or cost field.

```python
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------- provenance ----------

GridTier = Literal["live", "snapshot", "annual"]
DataOrigin = Literal["synthetic", "customer"]


class Provenance(Frozen):
    source: str  # "ccf@f584c54", "uk-carbon-intensity-api", "fixture:uk_london_2026-09-28"
    version: str
    tier: GridTier | Literal["vendored", "measured", "estimated", "synthetic"]
    retrieved_at: datetime | None = None


# ---------- inventory ----------

ResourceKind = Literal["ec2_asg", "ec2", "rds", "ebs", "s3", "batch"]


class Resource(Frozen):
    resource_id: str  # its name in the code with "-" for "_", e.g. "gpu-inference"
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
    active_mask_168: list[bool] | None = (
        None  # hour-of-week activity, Monday 00:00 of the region first
    )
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
    "region_shift", "decommission", "guardrail", "below_threshold", "insufficient_evidence"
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
    missing: list[Literal["inference", "earlier_run"]] = []  # what E is without: a model on
    # another machine, or the fixes taken from a stopped run


class RunManifest(Frozen):
    run_id: str
    mode: Literal["offline", "local", "live"]  # "live" only in old files
    data_origin: DataOrigin
    price_source: PriceSource | None = None  # None: there was no file with prices
    price_as_of: str = ""
    code: CodeRef | None = None  # commit and directory; None: the demo's, which is in no repository
    notes: list[str]  # what the reader has to know, e.g. why no fix was made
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
    methodology_version: str  # docs/METHODOLOGY.md (ADR-0041)
    policy_sha256: str = ""  # of the guardrails and thresholds in force
    models: dict[str, str]  # {"small": "gpt-oss:20b@low", "large": "gpt-oss:20b@medium"}
    tofu_version: str | None
    sci: SciResult | None


# ---------- delivery and what became of it (ADR-0068) ----------


class Delivered(Frozen):
    """What became of one draft."""

    candidate_id: str
    branch: str
    outcome: Literal["opened", "skipped", "failed"]
    reason: str = ""
    number: int | None = None
    url: str = ""
    kg_co2e_saved_yr: float | None = None  # proposed, never "saved": nobody merged it yet
    ledger_event_id: int | None = None  # of the sweep's run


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
    data_origin: DataOrigin | None = None  # these three: where the figure is from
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


# ---------- PR gate (docs/GATE.md) ----------

UtilisationBasis = Literal["observed", "observed_projected", "assumed"]


class ResourceChange(Frozen):
    address: str  # "aws_autoscaling_group.legacy_worker"
    change: Literal["added", "removed", "changed", "unchanged"]
    carbon_relevant: bool
    before: dict[str, str] = Field(
        default_factory=dict
    )  # instance_type, desired_capacity, region, ...
    after: dict[str, str] = Field(default_factory=dict)
    project: str = ""  # the name in GateResult.projects; "" when that is empty


class Projection(Frozen):
    address: str
    basis: UtilisationBasis
    kg_co2e_yr_before: float
    kg_co2e_yr_after: float  # central value
    kg_co2e_yr_after_low: float | None = None  # assumed basis only
    kg_co2e_yr_after_high: float | None = None
    kg_co2e_yr_before_low: float | None = None  # assumed basis only (same band as after)
    kg_co2e_yr_before_high: float | None = None
    kg_co2e_yr_delta_low: float | None = None  # range of the change, where several types may run
    kg_co2e_yr_delta_high: float | None = None  # (ADR-0038); else after minus before
    kg_co2e_yr_factors_low: float | None = None  # the change with the other published values
    kg_co2e_yr_factors_high: float | None = None  # (ADR-0042); equal: there are none
    kwh_yr_delta: float
    usd_yr_delta: float | None  # None: a price is missing, so the cost is unknown
    provenance: list[Provenance]
    quantified: bool = True
    reason: str | None = None  # why not quantified
    project: str = ""
    environments: list[str]  # its `Environment` tags, before and after (ADR-0047)
    environments_known: bool = False  # False: every rule for an environment covers it


class RuleExceeded(Frozen):
    """A policy rule whose own threshold is reached (ADR-0047)."""

    rule: str
    net_kg_co2e_yr: float  # of what it covers
    threshold_kg_co2e_yr: float


class GateSuggestion(Frozen):
    address: str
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
    project: str = ""


# Closed lists of codes, explained in docs/OPERATIONS.md (ADR-0060).
NotEvaluated = Literal["plan_failed", "plan_unusable", "plan_missing", ...]
Refused = Literal["configuration_refused", "evaluation_unusable", "check_not_written", ...]


class ProjectResult(Frozen):
    """One of several root modules that a pull request changes (GATE §3c, ADR-0039)."""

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
    reason_code: NotEvaluated | None = None  # also if only a part was not evaluated (ADR-0060)
    changes: list[ResourceChange]
    projections: list[Projection]
    suggestions: list[GateSuggestion]
    projects: list[ProjectResult]  # empty: one project, without a name
    accepted_by: str | None = None
    accepted_reason: str | None = None
    accepted_how: Literal["approval", "break_glass"] | None = None  # (ADR-0049)
    not_accepted: list[str]  # why someone's acceptance does not count (ADR-0048)
    exceeded: list[RuleExceeded]  # publish works these out itself, like the status
    ledger_run_id: str
    projection_event_id: int | None = None  # ledger event holding every projection
    data_origin: DataOrigin | None = None  # EG_DATA_ORIGIN; None: not declared (invariant 12)
    plan_source: PlanSource = "sandbox"  # "sandbox" | "plan-json" | "plan-pair" (ADR-0031)
    methodology_version: str  # publish refuses one that is not in `GATE_VERSIONS`
    price_source: (
        Literal["aws-price-list", "billing", "synthetic"] | None
    )  # None: no prices (ADR-0043)
    price_as_of: str  # YYYY-MM-DD or ""
    assumed_band: tuple[float, float] | None  # loads, 0 to 1, that assumed figures were made with
    assumed_gpu: float | None  # (ADR-0033); publish states these, not its own


class SourceBlock(Frozen):
    """Where a resource is written, for an annotation (ADR-0032). Untrusted in an evaluation."""

    path: str  # at most 4096 characters
    start: int  # first and last line of the block, from 1
    end: int


class GateEvaluation(Frozen):
    """runs/<run_id>/evaluation.json — the only input the privileged publish step reads from the
    unprivileged evaluate step (THREAT_MODEL B5). Untrusted there: size-capped, schema-validated
    with extra fields refused, bound to the trusted head SHA and repository, and re-rendered."""

    schema_version: Literal[1] = 1
    repo: str  # "owner/name", or "local"
    result: GateResult  # status before acknowledgement: never "accepted"
    reason: str | None = None  # why not evaluated
    notes: list[str] = Field(default_factory=list)
    comment: bool  # False only when the plan had no resource changes at all
    sources: dict[str, list[SourceBlock]] = Field(default_factory=dict)  # by `in_project`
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
    platform: Platform = "github"  # gitlab, azure, bitbucket: how the comment says to accept
    prices: dict | None = None  # only the prices that a figure used (core/prices.py)
    facts: list[Fact] = Field(default_factory=list)
    savings: list[SavingFact] = Field(default_factory=list)
    reason: str | None = None  # why it was not evaluated, before the policy was asked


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


class PredictedMachine(Frozen):
    """What a projection is of, so that it can be compared after deploy."""

    address: str
    project: str = ""
    instance_type: str
    count: int  # with its standby
    copies: int = 1  # a series counts the database once, whatever stands by
    region: str
    hours_per_year: float  # per instance
    telemetry: str  # the name of its series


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
```

## Validation rules outside the type system

- 29 Dec 2026 (E11, ADR-0067): the sweep's `RunManifest` has `data_origin`, `price_source`, `price_as_of`, `code` and `notes`. `Utilisation` has `mask_instances`, its mask is in the time of the region, and `datapoints` counts only hours whose load is known.
- 29 Dec 2026 (E11, ADR-0069): an advisory can be `by_hand`. `PredictedMachine.telemetry` is empty if only a file named by the address has its metrics.
- 29 Dec 2026 (E11, ADR-0068): `Delivery` and `Feedback` are new, with their kinds of evidence. A draft has the names of the blobs it replaces (`base`), the addresses it is about and its figure with the ledger event. `RunManifest` has `policy_sha256`.
  A saving or a rank by cost can be `None`. In a metrics file `stored_gb` and `unattached_days` need `as_of`.
- 29 Dec 2026 (E11, ADR-0071): `LlmCase` and `LlmLoad` are new, for the bake-off. `SciResult.missing` says what is not in the figure: the energy of a model on another machine, or of a stopped run.
- 29 Dec 2026 (E10, ADR-0066): the reason `not_mergeable`. `base_sha` and `head_sha` are still the tip of the target branch and the last commit of the pull request. What was planned as the head is the result of merging the two: its tree is in the ledger event
  `git.merge_tree`, with both commits.
- 29 Dec 2026 (E10, ADR-0065): `PilotSummary` and `Totals`, what `evidence summary --json` prints. Computed in `core/pilot.py`: `proposed…` are sums over the last result of each pull request, `merged…` over the result of its merged commit, `suggestions…` over all its
  runs. Each has its range, sorted: `low` is never above `high`.
  `runs_sha256` is made from the hashes of the runs' `evidence.json`, so the same runs can be shown to give the same summary. No name of a person, repository or resource is in it. `merged…` is `None` if no
  list of merged pull requests was given, and never to be added to `proposed…`.

- 28 Dec 2026 (E9, ADR-0060): `reason_code` in `GateResult`, `ProjectResult` and `Evidence`. Files of 0.6 do not have it and are still read. A gate run's ledger ends with an event
  `github.usage` before its last transition.

- 26 Dec 2026 (E6, ADR-0052 to ADR-0054): `RunInputs` (`inputs.json`) and `Evidence` (`evidence.json`) added. The ledger's table has two more columns, `previous` and `hash`:
  the hash of a row covers its content and the hash of the row before, and the first `previous` is made from the run's id. `metrics.load` events now carry `sha256`.

- 23 Dec 2026 (E2, ADR-0033): `.emissiongate/config.yml` and an organisation's file follow `ConsumerConfig` in
  `core/consumer.py`, published as `data/config.schema.json`. Every model there is strict: an unknown key is
  an error.

- 19 Nov 2026 (E1): `GateEvaluation` added. The gate is split into an unprivileged evaluate step
  and a privileged publish step; this is the artefact between them (GATE §5).

- 5 Oct 2026 (M6.5 invariant review): `Projection` gained `kg_co2e_yr_before_low/high` so a removal or
  a change to a resource without telemetry is published as a range on both sides; `GateSuggestion`
  gained `basis`, a delta range and its ledger event id; `GateResult` gained `projection_event_id`.

- `Utilisation` gained five optional fields on 5 Oct 2026 (M4): `running_hour_share`,
  `cpu_avg_off_mask`, `gpu_avg_off_mask`, `weekly_regularity`, `mask_coverage`. `schedule` savings use the
  off-mask utilisation (METHODOLOGY §3); `mask_coverage` stops a monthly pattern from passing as weekly.

- `PatchDecision.params` keys ⊆ candidate option names, values ∈ `allowed`. Anything else → re-ask once,
  then use `Candidate.default_params`.
- `Narrative` text is scanned for digits adjacent to `kg`, `kWh`, `t`, `%`, `$`, `USD`, `CO2`. Any match →
  discard the narrative and use the templated summary. Log `kind=fallback, detail.reason=numeric_claim`.
- `LedgerEvent.detail` holds scalars only; large payloads are stored by hash in `runs/<id>/blobs/`.
