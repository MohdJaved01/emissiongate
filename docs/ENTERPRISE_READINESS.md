# Enterprise readiness plan

This plan takes EmissionGate from a hackathon tool to a plugin that any organisation can run on its own
repositories. It is the checklist for that work, with how to do each part. It follows the conventions of
[BUILD_PLAN.md](BUILD_PLAN.md): work top to bottom, tick a box in the commit that completes it, and close
a phase only when its **Done when** criteria are shown with a command or test output.

> Status: in progress; written 11 Oct 2026, work started 25 Oct 2026 (see [Progress](#progress)).
> ADR-0018 to ADR-0021 were accepted on 19 Nov 2026, so the targets below marked *proposed* are now
> the accepted values in ADR-0021.

## Where we stand

30 December 2026, version 0.10.0. **Not ready for 1.0**: five of the eleven [exit criteria](#definition-of-production-ready-10-exit-criteria) are met, and most of what is missing needs people outside the project.

| | Criterion | Met | What shows it, or what is missing |
|---|---|---|---|
| 1 | Signed release | yes | the `release` workflow, and [how to verify one](../SECURITY.md#verifying-a-release) |
| 2 | Safe with untrusted code | **no** | built, and tested in `tests/security/`. **Nobody independent has reviewed it** |
| 3 | No increase passes without a person | yes | [threat model](THREAT_MODEL.md) B4, with a test for each control |
| 4 | Real code and plans | yes | OpenTofu 1.13 and Terraform 1.9.8 plans, modules, monorepos. On public modules 91% of the compute and disk resources get a figure (`tests/corpus`) |
| 5 | Figures with their origin | **no** | origin and golden tests are there. **No practitioner has reviewed the [methodology](METHODOLOGY.md)** |
| 6 | Evidence | **no** | verify, replay and export work. **Never stored in a real bucket with Object Lock** |
| 7 | Supply chain | **no** | all but the Scorecard: 6.9 of 10, and the target is 8. It needs a second maintainer who reviews |
| 8 | Legal pack | **no** | [published](compliance/README.md). **No lawyer has reviewed it** |
| 9 | Speed, runbooks, upgrades | yes | load tests in CI, [runbooks](RUNBOOKS.md), [upgrades](COMPATIBILITY.md#upgrade). No runbook was needed in a real incident yet |
| 10 | Two organisations, four weeks each | **no** | the [pilot guide](PILOT.md) is ready. **No organisation has started** |
| 11 | The sweep still works, and the invariants fit the product | yes | CI checks the score on every change. The invariants in `AGENTS.md` were rewritten for real data in ADR-0018 to ADR-0021 |

What this means for you: it can inform on a pull request today. Do not let it block one on infrastructure that matters.

## Starting point

**Keep.** These are the product's value and its safety case:

- The deterministic core: every published number comes from `core/`, with provenance and golden tests
  (ADR-0001).
- No capability to change infrastructure; the OpenTofu wrapper is plan-only (ADR-0003).
- Fail-closed guardrails in `policy.yaml`, advisory-only kinds and hard budgets.
- The append-only ledger of every tool and LLM call.
- A gate with no LLM, and a sweep whose LLM only chooses among allowed options.
- `make demo-offline score` on the synthetic estate. Keep it as the regression suite.

**Gaps between the hackathon build and production** (from reading the code on 11 Oct 2026):

| Area | Today | Needed |
|---|---|---|
| Data | billing, metrics and prices must be labelled synthetic (`tools/metrics.py`, `agents/collector.py`, `core/interventions.py`); the telemetry window is hard-coded (`orchestrator/machine.py`) | real billing and utilisation from the customer's own stores, with data origin in provenance (E11) |
| Packaging | factors, policy and `tofu/versions.tf` are found relative to the repo root (`config.py`, editable install); the wheel ships only prompts and templates | a self-contained wheel, a signed image and a GitHub Action (E2) |
| Coverage | 18 instance types vendored (every type CCF rates since 24 Dec, ADR-0036); the gate reads modules, monorepos and the main compute, database, search, cache and container types since E3 (ADR-0031, ADR-0036 to ADR-0040) | regions and storage factors reviewed (E4) |
| Untrusted input | the gate plans pull-request code after a regex-based screen | parser-based screening, sandboxing and trusted configuration (E1) |
| Delivery | live PRs, `sync-feedback`, `--resume` and the bake-off are built since 29 Dec (E11) | tried on a customer's repository; the bake-off run |
| Repository hygiene | no `LICENSE`, `NOTICE`, `SECURITY.md`, `CONTRIBUTING.md`, `CODEOWNERS` or Dependabot config; workflow actions pinned by tag | E7, E8 |
| SCM | an SCM interface with a GitHub adapter, also for GitHub Enterprise; a comment and a check run (ADR-0032) | GHES and check runs (E2); other SCMs later (E12) |

## What "plugin" means here

| Surface | What the organisation installs | Runs where | Phase |
|---|---|---|---|
| CLI (PyPI) and container image | `pip install emissiongate`, or the signed image | their runners | E2 |
| GitHub Action and reusable workflows | one workflow file, pinned to a release SHA | their GitHub runners, hosted or self-hosted | E2 |
| Plan-JSON mode | one step after the plan job they already run (Actions, Atlantis, Spacelift, env0, Terramate, TFC agents) | their pipeline | E2 |
| pre-commit hook | a local check before push | developer machines | E2 |
| GitLab, Azure DevOps, Bitbucket, Jenkins | a CI component, extension, pipe or shared library | their CI | E12 |
| Self-hosted GitHub App | an org-wide install with central policy and check runs | their infrastructure | E12, optional |
| Vendor-hosted service | — | a vendor's cloud | not in v1 |

**Recommendation.** v1 is customer-run only: there is no EmissionGate server, so customer code, plans,
billing and telemetry never leave the customer's boundary. That keeps the compliance scope small: no
service certification and no hosting DPA. GitHub comes first.

**Plan-JSON mode is the default for real repositories.** The customer's pipeline already plans with
real state, modules, data sources and its own credentials. EmissionGate parses that plan's JSON and never
executes the pull request's code. Sandboxed planning stays available for repositories without a plan job.

## Target architecture (v1)

```mermaid
flowchart LR
  subgraph C["Customer boundary"]
    PR["Pull request<br/>changes *.tf"] --> RUN["CI runner"]
    PJ["Their plan job<br/>real state, their credentials"] -->|"plan JSON"| RUN
    CFG[("Trusted config<br/>base commit or org repo")] --> RUN
    TEL[("Utilisation summaries<br/>customer storage")] --> RUN
    subgraph EG["EmissionGate image - pinned, signed"]
      READ["Plan-JSON reader, or<br/>sandboxed tofu plan without network"] --> CORE["Deterministic core<br/>factors, energy, policy"]
      CORE --> OUT["Comment, check run,<br/>evidence bundle"]
    end
    RUN --> READ
    OUT --> EV[("Evidence store<br/>WORM bucket or SIEM")]
  end
  OUT -->|"comment and check"| SCM["GitHub or GHES"]
  SCM --> H(["Human: applies a suggestion,<br/>acknowledges, or merges"])
```

## Release train

| Release | Adds | Audience |
|---|---|---|
| 0.2 | E0 and E1: decisions, threat model, hardened gate | maintainers only |
| 0.5 | E2: wheel, signed image, GitHub Action, plan-JSON mode | design partners, as a non-blocking check |
| 1.0 | E3–E10: coverage, reviewed methodology, policy hierarchy, evidence, supply chain, legal pack, operations, pilot | any organisation; may be a required check |
| 1.x | E11: the sweep on real data, with live fix PRs | organisations that opt in per repository |
| 2.0 | E12: GitLab, Azure DevOps, Bitbucket and Jenkins; optional GitHub App | — |

## Order of work

```mermaid
flowchart LR
  E0["E0 decisions"] --> E1["E1 gate hardening"] --> E2["E2 packaging"]
  E2 --> E3["E3 IaC coverage"] & E4["E4 methodology"] & E5["E5 policy, approvals"]
  E3 & E4 & E5 --> E6["E6 evidence"]
  E0 --> E7["E7 supply chain"] & E8["E8 legal pack"]
  E6 & E7 & E8 --> E9["E9 operations"] --> E10["E10 pilot, 1.0"]
  E10 --> E11["E11 sweep on real data, 1.x"] --> E12["E12 more platforms, 2.0"]
```

E7 and E8 can start on day one alongside E1; neither changes product code.

## How to work through this plan

- Each phase is an `E<n>` milestone, run with the same loop as `/milestone`: write a plan, write tests
  first for `core/`, implement, prove each **Done when**, run the invariant review, write an ADR for any
  changed decision, and make small commits that say why.
- E1 is security work on a public repository that invites others to copy its workflow. Develop it in a
  private fork or a draft GitHub security advisory, release the fix, then publish the notes.
- Human-run steps stay with a human, as `AGENTS.md` already requires: anything needing network, cloud
  accounts, GitHub App creation, signing keys or legal sign-off.

**First steps, this week:** E0 ownership and ADR-0018; add `LICENSE`, `SECURITY.md` and `CODEOWNERS`
(E7, E8); mark the docs "demo, not for production use" (E0); start the threat model and trusted
configuration (E1); add read-only default `permissions` and pin actions by SHA (E7).

## Progress

Boxes are ticked only when an item is complete. Partial work is listed here.

**25 Oct 2026 — E0, E1 (first controls), E7/E8 day-one items.**

| Phase | Done | Partial or waiting |
|---|---|---|
| E0 | demo warnings in README and USING_THE_GATE; `milestone` skill accepts `E<n>`; ADR-0018 to ADR-0021 accepted (19 Nov) and `AGENTS.md` invariants 10, 12, 13, 14 reworded, 15 added, `agent-check` passing; hackathon material in `docs/hackathon/`, augmentation log closed | ownership decided (19 Nov: the maintainer, personal project; `NOTICE`, `GOVERNANCE.md`); as reworded, invariant 12 (data origin on every figure) is met by the gate since 23 Dec (`EG_DATA_ORIGIN`, ADR-0029), and by the sweep only through its synthetic labels; invariant 10 is met by the evaluate job (ADR-0025), and the publish job's egress is open |
| E1 | trusted configuration (`--ci`, `--config-from-base`); tree export from git objects; acknowledgement bound to the head SHA with a permission check; escaped output; coverage in every comment; `tests/security/` | threat model written, not yet independently reviewed; security regression suite complete 23 Dec (each built control cites its tests, enforced by `test_threat_model.py`); parser-based screen built 22 Dec (`core/hclparse.py`, a fail-closed reader with no new dependency, and an allowlist in `core/safety.py`; `*.tf.json`/`*.tofu` now screened instead of refused, `templatefile()` templates and auto-loaded `*.tfvars` screened, checked against real `tofu` in `test_hcl_differential.py`), ADR-0023 accepted 22 Dec; the differential test passes against `tofu` in Linux CI; reference workflow: actions pinned by SHA, and since 19 Nov a two-step gate (evaluate with no token; `workflow_run` publish that validates `evaluation.json`, re-derives the status in `core/verdict.py`, and sets the `EmissionGate / carbon` check), which also covers fork PRs and refuses results it cannot trust: PRs that change `.github/`, other open PRs on the same commit, non-default bases, non-finite figures (`test_publish.py`, `test_workflows.py`); "not evaluated" now fails by default (`gate.not_evaluated_conclusion`, ADR-0022); still open in the reference workflow: engine pinned to a release and publish-job egress (evaluate has none, ADR-0025); `zizmor` 1.33.1 and `actionlint` 1.7.12, pinned by hash, run in CI on every workflow since 22 Dec with no findings (one reviewed suppression: `workflow_run` in publish, by design), and the publish job no longer writes `$GITHUB_ENV`; team-membership checks not started; sandboxed planning partly built 22 Dec (ADR-0024: allowlisted environment, empty home and CLI config, read-only inputs, generated offline provider override, so a PR's provider block written for real AWS now plans; network and user isolation in `scripts/sandbox.sh` per ADR-0025, accepted: the evaluate step and this repository's tests run with no network as an unprivileged user; publish-job egress still open) |
| E2 | everything that can be built (ADR-0026 to ADR-0035), and release 0.2.0, 23 Dec | for the owner: PyPI trusted publisher, Marketplace listing. Not tested on a real system: GitHub Enterprise Server, and the plan recipes other than GitHub Actions |
| E3 | everything (ADR-0036 to ADR-0040), 24 Dec, released as 0.3.0, 26 Dec | — |
| E4 | everything that can be built (ADR-0041 to ADR-0046, accepted), 26 Dec, released as 0.4.0; reviewed by the invariant and methodology agents, findings fixed | the methodology review, by a person outside the project. The second grid value for the US came on 30 Dec with 0.10.0 (ADR-0074): it is of the same source, for a smaller area |
| E5 | everything that has something to guard today (ADR-0047 to ADR-0051), 26 Dec, released as 0.5.0 | — (what depended on live pull requests came with E11) |
| E6 | everything in the engine and the Action (ADR-0052 to ADR-0054, accepted), 26 Dec, released as 0.6.0: chained ledger, `evidence.json`, replay, export, copies without names, and an example workflow that signs and stores | signing and storing for real: needs a release with E6, and a bucket with Object Lock in the owner's account |
| E7 | everything that can be built (ADR-0055 to ADR-0057), 28 Dec, released as 0.6.1: scans of code, packages, secrets, licences and the image; fuzzing; rules for `main` and release tags as files; runbook; security reviewer | for the owner: the Best Practices badge, PyPI. The Scorecard is 6.9 of 10, and 8 needs a second maintainer who reviews |
| E8 | everything that can be built (ADR-0058, ADR-0059), 28 Dec, released as 0.6.2: sign-off, notices of the Go code, `docs/compliance/`, tests that nothing phones home | for the owner: a lawyer's review and the trademark search |
| E9 | everything (ADR-0060 to ADR-0063), 28 Dec, released as 0.7.0: budgets with load tests, GitHub's limits and failures, codes for reasons, logs, OpenTelemetry spans as a file, runbooks, files of the version before | runbooks not yet tried in a real incident; the pilot (E10) will show |
| E10 | everything that can be built (ADR-0064 to ADR-0066), 29 Dec, released as 0.7.1: docs site, example repositories, pilot guide with `evidence summary`, go/no-go | the pilot itself, and what [is missing for 1.0](#where-we-stand) |
| E11 | everything that can be built (ADR-0067 to ADR-0071), 29 Dec, released as 0.8.0: the sweep on a customer's plan, metrics and prices; loads from CloudWatch and Prometheus, also for the gate; pull requests after an approval, `sync-feedback`; `--resume`; a schedule in GitHub Actions; a company's model endpoint; the bake-off | for the owner: a run on real data with a labelled sample, the example role in IAM Access Analyzer, the scheduled workflow and `deliver` on a real repository, and the bake-off with Ollama |
| E12 | the gate for other platforms (ADR-0072, ADR-0073), 29 Dec, released as 0.9.0: one job for GitLab, Jenkins, Azure DevOps and Bitbucket Cloud; `plan-strip` | a trial on a real server of each. The GitHub App, the run task and a hosted service are not built unless a pilot needs them |

Behaviour changes in E1: a PR whose plan has resource changes but none carbon-relevant now gets a comment
stating coverage (before, no comment); an acknowledgement is the label plus a pull-request review on the
head commit by someone with write access (before, the label plus a comment, matched by time).

---

## E0 — Decisions and ground rules  `[x]`

- [x] **Ownership and IP.** Confirm the code may be published and maintained under Apache-2.0. Check the
  hackathon terms and any employer IP or open-source policy (the demo video is on a corporate
  SharePoint). Decide the steward: an individual, a company, or a foundation such as the Green Software
  Foundation. Record the steward in `GOVERNANCE.md`. *Decided 19 Nov 2026: the maintainer owns it as a
  personal project and is the steward; `NOTICE` and `GOVERNANCE.md` say so.*
- [x] **Delivery shape.** Accept or change the recommendation above in ADR-0018, *Customer-run plugin:
  CLI, image, GitHub Action and plan-JSON mode; no hosted service in v1*. It amends ADR-0009 and ADR-0015.
- [x] **Invariants for real data.** The invariants in `AGENTS.md` assume synthetic data and a laptop.
  Write the ADRs first, then update `AGENTS.md`:
  - Invariant 12 (*all data is synthetic*) becomes: customer data stays in the customer's boundary; demo
    and test data are synthetic and labelled; every figure records its data origin
    (`synthetic` | `customer`).
  - Invariant 3 (*no capability to change infrastructure*) stays as it is. ADR-0019 decides how telemetry
    is read. Either the customer stages exports and EmissionGate reads files (recommended for v1), or a
    read-only reader uses an allowlist of API actions and ships a read-only IAM policy.
  - Invariant 10 (*offline*) becomes: the gate runs with network egress blocked except to the declared
    SCM API. The offline demo is unchanged.
  - Invariant 13 (*secrets*) becomes: short-lived credentials only — the Actions token, OIDC federation
    and GitHub App installation tokens.
  - Invariant 14 (*the gate informs*) gains the approval rules from E5.
- [x] **Support matrix v1.** GitHub.com and GHES (choose the oldest GHES version to support), Linux amd64
  and arm64 runners, OpenTofu ≥ 1.8 and Terraform plan JSON as input, AWS first.
- [x] **Compatibility contract.** Semantic versioning covers CLI flags, config and policy schemas, exit
  codes, the comment marker, the check-run name, the ledger and evidence schemas and `GatePrediction`.
  Removals follow one minor release of deprecation warnings.
- [x] **Targets.** Confirm or change the proposed targets used below: coverage, latency, Scorecard score,
  vulnerability fix times and the test coverage floor.
- [x] **Hackathon material.** Move the pitch deck, demo script and augmentation log under
  `docs/hackathon/`, leaving git history as it is. Decide whether the augmentation log continues
  (decided: it does not).
- [x] **Expectations.** Until 1.0, mark the README and `USING_THE_GATE.md` "demo, not for production use".
- [x] **Agent workflow.** Let the `milestone` skill accept `E<n>` from this file. Edit the canonical
  `.agents/skills/milestone/SKILL.md`, then run `make agent-check`.

**Done when:** ADR-0018, ADR-0019 and the invariant ADRs are accepted, `AGENTS.md` is updated, and
`make agent-check` passes within the 24 KiB budget.

## E1 — Gate hardening for untrusted pull requests  `[ ]`

The gate reads code from pull requests. An organisation must be able to run it on every PR and make its
check required. Follow GitHub's security hardening guidance for Actions; the items below are the
minimum controls.

- [ ] **Threat model.** Write `docs/THREAT_MODEL.md`:
  - Assets: integrity of the check result, tokens, the runner, customer telemetry, evidence.
  - Actors: PR author, fork contributor, reviewer, maintainer, a compromised dependency.
  - Trust boundaries: the PR tree, the engine, OpenTofu, the SCM API, data stores.
  - STRIDE per boundary, with the control for each threat. Review it at every release.
- [x] **Trusted configuration.** These come only from trusted sources — action inputs, the base commit,
  or an organisation config repository — never from the pull request's working tree: policy,
  suppressions, factors, prices, telemetry summaries and tool paths.
  - In CI mode there is no `.env` loading, and binaries come from the image only.
  - How: `load_settings(trusted_root=…, ci=True)`; read base-branch files with
    `git show <base_sha>:<path>`.
  - Test: editing any of these inside a PR does not change the result.
- [x] **Faithful tree export.** Materialise the base and head trees from the commit objects alone
  (`git ls-tree -r -z` with `git cat-file --batch`). Check that the exported file list equals the
  commit's tree.
- [x] **Acknowledgement bound to the head commit.** Decide acceptance from server-side records tied to
  the head SHA, such as a pull-request review whose `commit_id` equals the head SHA. Check the
  acknowledger's permission (`GET /repos/{o}/{r}/collaborators/{user}/permission`) or team membership.
- [x] **Parser-based screen.** Replace the regex screen in `core/safety.py` with a parser-based
  allowlist.
  - It covers every file OpenTofu loads: `.tf`, `.tf.json`, `.tofu`, `.tofu.json`, variable files, and
    local modules recursively.
  - By default, it denies anything that reads outside the configuration or can reach a network at plan
    time.
  - A refusal stays "not evaluated" (since ADR-0022 a failing check by default).
  - Check the parser's licence. *(22 Dec: our own reader, Apache-2.0, no new dependency; ADR-0023,
    accepted.)*
- [x] **Sandboxed planning.** Defence in depth for sandbox mode. OpenTofu runs:
  - with no network, as an unprivileged user, on read-only inputs;
  - with its working and data directories outside the checkout;
  - with an environment allowlist instead of a denylist;
  - with a provider configuration that EmissionGate generates for offline use.
  *(22 Dec, ADR-0024: environment allowlist with an empty home and CLI config, read-only inputs,
  home and data directories outside the checkout, and a generated offline provider override are
  built. No network and an unprivileged user: `scripts/sandbox.sh` (bubblewrap), ADR-0025, accepted
  22 Dec; CI runs the isolation check, all tests and the offline demo inside it.)*
- [x] **Untrusted text in output.** Escape addresses, attribute values, tool errors and reasons for
  Markdown and HTML; cap their length; neutralise mentions and links. Validate attribute values against
  their expected formats before display.
- [ ] **Reference workflow.**
  - Per-job `permissions`: `contents: read`, plus `pull-requests: write` or `checks: write` only where
    needed.
  - Actions pinned by full SHA; the engine pinned by version and image digest.
  - `zizmor` and `actionlint` pass in CI. *(22 Dec: the `workflow-lint` job, any finding fails; the one
    suppression is the publish job's `workflow_run` trigger, the two-workflow pattern itself.)*
  - No `pull_request_target` job that checks out PR code.
  - Fork PRs use the two-workflow pattern; the privileged job only reads a schema-validated JSON
    artefact.
  - Runner egress restricted. *(22 Dec: the evaluate job has none, in `scripts/sandbox.sh`, ADR-0025;
    the publish job, which needs the SCM API, waits for the E2 container, decided 23 Dec: an
    egress-filtering action would add third-party code with root to the one job that holds the token.)*
- [x] **Visible coverage.** Every comment states how many changed resources were seen, quantified and
  not quantified, with reasons. A PR gets no comment only when its plan has no resource changes at all.
- [x] **Security regression suite.** `tests/security/` holds one test per control and runs in CI.
  *(23 Dec: every threat in `docs/THREAT_MODEL.md` has an ID, and every built control names its tests;
  `test_threat_model.py` fails when that mapping breaks, and a skipped test fails the CI run. In copies
  of the repository, the built controls were broken in 56 ways, at least one per control, and each
  control's own tests caught every one. CI also runs the sandbox check outside the sandbox, where most
  of its probes must fail.)*
- [ ] **Independent review.** Before 1.0, someone outside the build (external if possible) reviews the
  gate's security. P0 and P1 findings are fixed.

**Done when:** the threat model is reviewed; every control has a passing test; the reference workflow
passes `zizmor` and `actionlint` with no high findings; the review has no open P0 or P1.

## E2 — Packaging and distribution (the plugin)  `[ ]`

- [x] **Self-contained wheel.** Move factors, the default policy, `tofu/versions.tf` and fixtures into the
  package (`src/emissiongate/data/`, read with `importlib.resources`). Keep the provenance of `factors/`
  and its "never edit by hand" rule. Test: install the wheel in a clean venv and run `gate` and the
  offline demo from an empty directory. *(23 Dec, ADR-0026: `scripts/check_wheel.sh` does this in CI,
  in the sandbox, where the repository is not visible.)*
- [x] **Locked dependencies.** Use `uv lock`, or pip-tools with hashes. CI and the image install from the
  lock. Test on Python 3.12 and 3.13. *(23 Dec, ADR-0027: `requirements/`, compiled by uv and installed by
  pip with hashes, in CI on both versions and in the reference workflows. The image will use it too.)*
- [x] **Container image.**
  - Multi-stage build; OpenTofu pinned and checksum-verified.
  - Provider mirror baked in, with lock hashes for amd64 and arm64.
  - Runs as non-root and works with a read-only root filesystem; minimal base image (check its licence).
  - SBOM and provenance attached; signed with cosign.
  *(23 Dec, ADR-0028: the image builds from pinned inputs and CI tests it on both
  architectures with no network, a read-only root and no privileges. ADR-0035: published at
  `ghcr.io/mohdjaved01/emissiongate` with SBOM, provenance, a cosign signature and the source code of its
  copyleft parts; the digest is in `image.lock`.)*
- [ ] **GitHub Action.** `action.yml` runs the image by digest, writes a job summary, has its own release
  tags and a Marketplace listing.
  - Inputs: `mode` (`plan-json` | `sandbox-plan`), plan paths, `policy-source`, `telemetry-source`,
    `report` (`comment`, `check-run` or both).
  - Outputs: `status`, `net_kg_co2e_yr`, `coverage`, `evidence-path`.
  *(23 Dec, ADR-0030: `action.yml` with `evaluate` and `publish`, the outputs, the job summary, and
  publish limited to GitHub's API. Until an image is published it builds one from its own commit. Since
  ADR-0031 it also takes plan files, and since ADR-0032 `report`. Since ADR-0035 a release runs the published image. Still
  open: the Marketplace listing, which only the owner can make.)*
- [x] **Check run.** *(23 Dec, ADR-0032: annotations on the lines a pull request adds.)* A named check, `EmissionGate / carbon`, with a summary and annotations on changed
  lines, so branch protection can require it. Keep exit codes for other CIs.
- [x] **Plan-JSON mode.** *(23 Dec, ADR-0031, [PLAN_JSON.md](PLAN_JSON.md). CI tests it on plans
  OpenTofu writes, one of them against a state, and on a Terraform 1.9.8 plan from a public repository. The
  recipes other than GitHub Actions follow the platforms' documentation and have not been run there; for
  Spacelift and env0 the documentation leaves gaps, which the recipe names.)*
  - `emissiongate gate --plan-json plan.json` reads one plan made against real state, with before and
    after from `resource_changes`.
  - `--base-plan` and `--head-plan` compare two configurations.
  - Validate `format_version` and enforce size limits.
  - Write recipes for Actions with an existing plan job, Atlantis, Spacelift, env0, Terramate and TFC
    agents.
- [x] **Consumer configuration.** *(23 Dec, ADR-0033, [CONFIGURATION.md](CONFIGURATION.md). A
  repository can still raise a threshold its organisation set; limits come with E5.)* `.emissiongate/config.yml` is versioned, validated against a JSON
  Schema, and read from the base commit. Organisation defaults come from a central repository.
  `emissiongate config validate` checks it.
- [x] **SCM adapter.** *(23 Dec, ADR-0032. Tested against mocks; no GitHub Enterprise Server was
  available.)* A `tools/scm/` protocol (comment upsert, check result, labels, reviews,
  permissions), with GitHub as the first implementation. The API base URL is configurable for GHES, and
  pagination has no 10-page cap.
- [x] **Local use.** *(23 Dec, ADR-0034, [LOCAL.md](LOCAL.md).)* A pre-commit hook, and `emissiongate gate --local` before push.
- [x] **Release pipeline.** *(23 Dec, ADR-0035, [RELEASING.md](RELEASING.md): v0.2.0 is out, and the steps in
  `SECURITY.md` verify it. The changelog is written by hand; immutable releases protect the tags.)*
  - Semantic versioning, a changelog (release-please or similar) and signed tags.
  - Each release ships: wheel, sdist, image, action tag, SBOM and provenance.
  - Verification steps documented.

**Done when:** a new repository adopts the gate with one workflow file pinned to a release; a clean
machine installs from PyPI; the image signature and provenance verify; plan-JSON mode is tested on
OpenTofu and Terraform plans.

*(23 Dec: the demo estate runs v0.2.0's commit with the published image; signature, provenance, SBOM and release
verify; both kinds of plan are tested. Two things differ. Adoption takes two workflow files, because E1 keeps the
token away from the pull request's code. PyPI waits for the owner's trusted publisher; until then the wheel is on the
release page.)*

## E3 — Real-world Terraform and OpenTofu coverage  `[x]`

- [x] **Modules.** Read `resource_changes`, recurse into `child_modules`, and show module addresses.
  *(23 Dec, with plan-JSON mode, ADR-0031. Resources in local modules used to be missing from the result.
  Suggestions, and telemetry by name, are still for the root module only.)*
- [x] **Monorepos.** Find the root modules a PR changes: directories with `terraform`, backend or
  provider blocks, or a project list like Atlantis's. Evaluate each one. Post one comment with a section
  per project and a PR total. *(24 Dec, ADR-0039. Plans made elsewhere come as a directory with a file for each.
  Telemetry is still used only where there is one project.)*
- [x] **Variables and workspaces.** Resolve region references from the plan's `variables`; support var
  files per project, and workspaces. *(24 Dec, ADR-0039.)*
- [x] **Region.** Use the resource-level region from the plan, then the provider configuration, else
  "not quantified". Never a default. *(24 Dec, ADR-0037 and ADR-0039.)*
- [x] **Resource types.** Add them roughly in order of typical energy use:
  - compute: EC2 (launch templates in modules, mixed-instances policies), EKS managed node groups, ECS
    on EC2 and Fargate, Lambda;
  - data and ML: RDS and Aurora, ElastiCache, OpenSearch, Redshift, SageMaker endpoints;
  - storage: EBS, S3.

  *(24 Dec, ADR-0036 and ADR-0038. Lambda, S3 and serverless kinds are listed as "not assessed": their energy
  follows their use, which a plan does not say.)*

  Each type needs a contract, a METHODOLOGY section, a golden test and factor provenance. Use the
  `add-intervention` skill for new templates.
- [x] **HCL editing.** `core/hcl.py` edits the estate's known shape. Suggestions and sweep fixes on real
  code need an editor that preserves formatting. Evaluate tree-sitter-hcl and hcledit, check licences,
  and record the choice in an ADR. Templates only, never free-form HCL (ADR-0005). *(24 Dec, ADR-0040: neither, but an
  editor on our own reader. Resources in modules still get no suggestions.)*
- [x] **Corpus.** Build a test corpus from public Apache-2.0 or MIT module examples (for example
  terraform-aws-modules; check each licence), plus plan JSON fixtures from several OpenTofu and Terraform
  versions.

**Done when:** on the corpus, the quantified share of changed EC2, ASG, RDS and EBS resources meets the
E0 target (*proposed* 90%); a PR touching three projects in a monorepo gets one comment with three
sections. *(Met 24 Dec: 64 of 70 resources, 91%, `tests/corpus`; and
`test_gate_scenarios.py::test_a_monorepo_gets_one_comment_with_a_section_for_each_changed_project`.)*

## E4 — Methodology, factors and the numbers organisations will quote  `[ ]`

- [x] **Reproducible extraction.** `factors/README.md` says the factors were extracted by script, but the
  script is not in the repository. Commit it.
  - Pin the upstream commit and record checksums.
  - Extract every instance type and region. Today there are 18 instance types, enough for the synthetic
    estate only.
  *(24 Dec, brought forward because the E3 target needs it: `scripts/extract_factors.py`, 1,172 EC2 types and 304
  RDS classes, ADR-0036.)*
- [x] **Update process.** A scheduled job opens a PR when upstream changes. Each upstream version gets a
  new file, an ADR, a golden re-run and a methodology-auditor review. Every figure keeps its version
  (already built). *(26 Dec, ADR-0044: a monthly job keeps one issue up to date instead of opening a PR; it cannot write code.)*
- [x] **Grid intensity.** Review how current the annual regional factors are. Evaluate sources with
  provenance and licence checks: Ember annual data, provider-published figures, or a customer's own
  Electricity Maps or WattTime licence. Tiers stay labelled. *(26 Dec, ADR-0044: reviewed. CCF stays the factor and Ember is the second
  value beside it. A customer's own factor is not built: invariant 5 would have to change.)*
- [x] **Scope statement.** *(26 Dec, ADR-0041: METHODOLOGY §0.)* Write down what is in scope:
  - Location-based operational emissions of cloud usage (the customer's Scope 3, category 1).
  - Market-based figures only if the customer supplies contractual instruments.
  - Embodied emissions optional and labelled (CCF publishes embodied coefficients).
  - Networking: state whether it is in or out.
- [x] **Uncertainty.** *(26 Dec, ADR-0042.)* Keep ranges for assumed load. Add documented uncertainty for observed figures
  (coefficient minimum and maximum). Never show a point estimate as exact.
- [x] **Calibration (M10).** Compare predicted with observed after deploy, and report the error by basis
  in the evidence export. *(26 Dec, ADR-0045: `emissiongate calibrate`. Its result is a file with a ledger; the evidence bundle takes
  it in E6.)*
- [x] **Reconciliation.** Compare monthly totals with the provider's own carbon reports (AWS Customer
  Carbon Footprint Tool, Azure Emissions Impact Dashboard, Google Cloud Carbon Footprint). Explain
  differences; never force agreement. *(26 Dec, ADR-0046: `emissiongate reconcile` for AWS, whose carbon data export replaced
  that tool. Azure and Google Cloud come with their factors in E12.)*
- [x] **Cost.** Replace synthetic prices with the customer's billing (effective cost) or public
  price-list files, and label the source.
  *(23 Dec, ADR-0029: cost is optional in the gate. A missing price used to stop the carbon figure too, so any
  repository without the demo's `prices_synthetic.json` was "not evaluated". Now the carbon is published
  and the cost is stated as unknown.)* *(26 Dec, ADR-0043: `emissiongate prices` for the gate; the sweep gets them in E11.)*
- [ ] **Review.** A carbon-accounting practitioner reviews the methodology. Its version appears in every
  comment and evidence bundle. *(26 Dec: the version is in every comment, and [a pack for the reviewer](review/methodology-review-pack.md)
  is ready. Waiting for a person to do it.)*

**Done when:** the factors cover the E0 target share of instance types in the corpus (*proposed* 95%); the
methodology review is published; every comment shows the methodology version, factor version, tier,
data origin and uncertainty. *(26 Dec: all but the review. Coverage is 34 of 34 types, `tests/corpus`.)*

## E5 — Policy-as-code and human-approval guardrails  `[ ]`

- [x] **Policy schema.** A pydantic model and a published JSON Schema for policy, suppressions and
  config, each with a `version`.
  - Unknown keys or wrong types fail closed. The same for the whole `policy.yaml` since ADR-0047.
  - `emissiongate policy validate`, and `policy test` (fixtures in, expected verdicts out).
- [x] **Hierarchy.** (ADR-0047) Policy resolves organisation, then repository, then path.
  - A repository can only make guardrails stricter: protected tags, required tags, advisory-only kinds.
  - Thresholds can move only within organisation bounds.
  - Policy files are owned by CODEOWNERS.
- [x] **Who can accept an increase.** (ADR-0048)
  - Named teams and users. Not CODEOWNERS: GitHub can require its reviews itself.
  - Separation of duties: the acknowledger is not the PR author. On by default for production
    environments.
  - A minimum reason length, an optional ticket pattern, and per-environment thresholds.
  - One acknowledgement per head SHA (E1).
- [x] **Break-glass.** (ADR-0049; the evidence export is E6) A restricted override for incidents. It is always recorded and listed in the
  evidence export.
- [x] **Error semantics.** `min_coverage` (ADR-0050). `on_error` is `gate.not_evaluated_conclusion`, whose default is
  `failure` (ADR-0022).
- [x] **Suppressions.** `sync-feedback` came with E11 (ADR-0068). Owner, reason and expiry are required. Expired entries are reported.
  `sync-feedback` proposes changes by PR, never by a direct commit.
- [x] **Sweep guardrails.** Built in E11 (ADR-0068). Opt-in per repository, a PR rate limit per repository, quiet hours, and an
  organisation kill switch. Advisory-only kinds stay advisory.
- [x] **LLM guardrails.** (ADR-0051; an enterprise endpoint since E11, ADR-0071) These apply to the sweep only; the gate stays free of any LLM.
  - A provider allowlist: local by default; enterprise endpoints through the existing
    OpenAI-compatible path.
  - Typed facts only in prompts, with tag values allowlisted.
  - Tags, HCL comments and PR text treated as untrusted prompt input, with an injection test suite.
  - Schema validation and the numeric-claim filter (already built).
  - PR bodies sanitised, and AI-written narrative labelled.
  - `EG_LLM_PROVIDER=none` as a kill switch.

**Done when:** the reference policies pass `policy test` in CI; the approval rules are tested (team,
separation of duties, new head SHA); break-glass is recorded; the injection suite passes.

## E6 — Audit trail and evidence  `[ ]`

- [ ] **Tamper evidence.** Hash-chain the ledger rows: each row stores the previous row's hash. Put the
  root hash in the manifest and sign the manifest (Sigstore, or the customer's KMS). Add
  `emissiongate ledger verify`. *(26 Dec, ADR-0052: built and tested, but for the signature. The engine does not sign; the example
  workflow does, with GitHub's attestations, and has not run yet.)*
- [x] **Evidence bundle.** (ADR-0052: `evidence.json`, and the evaluate run beside it) One per run, with a versioned schema:
  - hashes of the inputs (plan JSON, policy, factors, telemetry summary);
  - the engine version and image digest;
  - the result, the comment and the acknowledgement record.
- [ ] **Customer-owned retention.** Export to WORM storage (S3 Object Lock, Azure immutable blobs, GCS
  bucket lock) or to a SIEM as JSON Lines. Actions artefacts expire (90 days on public repositories), so
  they are not the record. *(26 Dec: JSON Lines are built. The [example workflow](../examples/workflows/emissiongate-evidence.yml) for S3 is
  written and linted, but not tried on a real bucket; Azure and Google Cloud are only pointed to.)*
- [x] **Replay.** (ADR-0053) `emissiongate gate --replay <bundle>` reproduces the stored result exactly.
- [x] **Personal data.** (ADR-0054) The ledger holds logins and reason text. Document this, set retention, and
  offer pseudonymisation.

**Done when:** `ledger verify` detects any edit; replay reproduces a stored result; the reference setup
writes bundles to WORM storage. *(26 Dec: the first two. The third needs a real bucket.)*

## E7 — Supply chain and SDLC security of this repository  `[ ]`

- [x] **Repository controls.** Rulesets on `main`:
  - required reviews, with CODEOWNERS for `core/`, `data/` and `.github/`;
  - required checks and signed commits; no force pushes.

  Maintainers use 2FA or passkeys.
  *(28 Dec: the rules for `main` and for release tags are files that match the workflows, `.github/rulesets/`, and are switched on.
  Reviews wait for a second maintainer, and signed commits are not asked for: ADR-0057.)*
- [x] **Workflow hardening.** Read-only default `permissions`, actions pinned
  by SHA, `zizmor` and `actionlint` in CI, and an egress policy on runners.
  *(22 Dec: read-only default permissions, SHA pins and `zizmor`/`actionlint` in CI are done; CI's
  tests and the evaluate job run with no network (ADR-0025). 28 Dec: the policy for the jobs that need the network is written
  down: the jobs that sign or publish download only what is pinned, and there is no agent from someone else on the runner, ADR-0057.)*
- [x] **Scanning.** *(`security.yml`, ADR-0055 and ADR-0056.)*
  - Code: CodeQL (Python and Actions), and Bandit's rules in ruff.
  - Dependencies: OSV-Scanner.
  - Secrets: gitleaks, plus GitHub secret scanning with push protection.
  - Image: Grype, with exceptions that end.
  - Licences: a test with an allowlist that blocks GPL, LGPL, AGPL and BUSL in runtime dependencies.
    It found one: `pycountry` (LGPL-2.1), which codecarbon needs, is an exception by name.
- [x] **Updates.** Dependabot for pip, Actions and Docker, with human
  review and no auto-merge; a weekly job for OpenTofu, the provider and the tools that are pinned by hash.
- [ ] **Release integrity.**
  - Build in an isolated, tag-triggered workflow. *(done, ADR-0035)*
  - SLSA provenance from GitHub artifact attestations. *(done, ADR-0035)*
  - PyPI Trusted Publishing with attestations *(prepared; the owner has to add the publisher)*; keyless cosign signatures; a CycloneDX SBOM. *(done, ADR-0035)*
  - Document `gh attestation verify` and `cosign verify` for consumers. *(done, `SECURITY.md`)*
- [ ] **Posture.** OpenSSF Scorecard in CI *(done; the first result, 28 Dec, is 6.6 of 10)* and the OpenSSF Best Practices badge *(the owner has to register the project)*.
- [x] **Disclosure.** A `SECURITY.md` with private vulnerability reporting, supported versions and
  response targets. Advisories and CVEs go through GitHub. The incident runbook is in `docs/MAINTAINING.md`.
- [x] **Fuzzing.** Hypothesis on the HCL screen, the plan JSON reader and the comment
  renderer, with new examples on a schedule. *(It found a link that the comment's escaping let through. The review found what it had missed: an empty value could let HTML in.)*

**Done when:** Scorecard meets the E0 target (*proposed* 8/10); every release verifies; no high or
critical vulnerability is open past its target fix time. *(28 Dec: the last two hold. The Scorecard was 6.6 before the rules for `main` were on, and 6.9 after. Nought points were for reviews
and contributors (one maintainer), for the project's age (under 90 days, until 3 Jan), for the badge, and for fuzzing, where it does not know Hypothesis.)*

## E8 — Compliance and legal pack  `[ ]`

- [x] **Licence files.** `LICENSE` and `NOTICE`, with the CC BY 4.0 attributions for grid data.
  - Third-party notices (ADR-0059): `third_party/go-notices.txt` has the notices of about 600 Go modules inside OpenTofu and the AWS provider. Made from the modules
    themselves and not from the SBOM, which has no licence texts.
  - The image has the MPL-2.0 texts; the source code is published beside it (ADR-0035).
- [x] **Contributions.** (ADR-0058) DCO sign-off with a required check, no CLA. `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `GOVERNANCE.md` with the maintainers, `SUPPORT.md`, templates
  for issues and pull requests.
- [ ] **Name.** Looked for on the web, in package registries, on GitHub and among domains, 28 Dec 2026: nobody else uses it ([result](compliance/LEGAL_QUESTIONS.md#the-name-emissiongate)). The search in the
  trademark registers is the owner's to order, before any commercial use.
- [x] **Privacy.** [PRIVACY.md](compliance/PRIVACY.md): what data, where it goes, how long it stays; [a template for a DPIA](compliance/DPIA_TEMPLATE.md). Two tests hold the statement that nothing phones home. Writing them
  found that a file in a branch could make CodeCarbon write files with the user's rights, and send details of the machine and the login name away; fixed (THREAT_MODEL B2.11).
- [x] **Procurement pack** in [`docs/compliance/`](compliance/README.md): security overview with data flow, threats and how to verify a release; vulnerability management policy; a self-assessment against NIST SSDF 1.1 (not
  signed, so not an attestation); answers for questionnaires (the texts of SIG and CAIQ belong to their publishers and are not copied); why SOC 2 does not apply. There is no penetration test to summarise yet, and
  it says so.
- [x] **EU Cyber Resilience Act.** [Our reading](compliance/CYBER_RESILIENCE_ACT.md), from the Regulation and the Commission's guidance of 2026: outside it today, because a natural person gives the software away; what would change that.
- [x] **Carbon claims.** [What the figures are and what may be said with them](compliance/CARBON_CLAIMS.md): CMA, FTC, EU rules, GHG Protocol, ESRS E1. The README no longer shows a "payback ratio".
- [x] **AI governance.** [AI_GOVERNANCE.md](compliance/AI_GOVERNANCE.md): models, oversight, EU AI Act, ISO/IEC 42001 and NIST AI RMF. Text by a model is marked for programs too.
- [ ] **A lawyer's review.** The [eleven questions](compliance/LEGAL_QUESTIONS.md) are written down, each with what we assume until then.

**Done when:** counsel has reviewed the pack; `LICENSE` and `NOTICE` are in place; `docs/compliance/` is
published.

## E9 — Reliability, scale and operations  `[x]`

- [x] **Budgets** (ADR-0062). Gate p95 runtime meets the E0 target on the reference repository (*proposed* 60 s). A
  10,000-resource plan stays within a memory budget. Projects are evaluated in parallel.
- [x] **SCM API behaviour** (ADR-0060). Handle primary and secondary rate limits and `Retry-After`; back off with
  jitter; use conditional requests; make comment and check updates idempotent; use concurrency groups.
- [x] **Errors** ([OPERATIONS.md](OPERATIONS.md)). A documented error taxonomy and exit codes, machine-readable `not_evaluated` reasons,
  and a job summary.
- [x] **Observability** (ADR-0061). Structured JSON logs without payloads or tokens, with a redaction filter and a
  test for it. Optional OpenTelemetry. Run metrics go in the evidence export; there is no dashboard in
  v1 (ADR-0009).
- [x] **Runbooks** ([RUNBOOKS.md](RUNBOOKS.md)). Write runbooks for:
  - the check is red for everyone;
  - a factor update;
  - a broken image or provider mirror;
  - an SCM outage;
  - a false positive;
  - a release rollback.
- [x] **Upgrades** (ADR-0063). Config migrations, deprecation warnings, and support for the previous minor version.

**Done when:** load tests meet the budgets; fault-injection tests (API 5xx, timeouts, malformed plan JSON)
behave as documented; the runbooks are reviewed.

## E10 — Documentation, pilot and 1.0  `[ ]`

- [x] **Docs site** (ADR-0064), [mohdjaved01.github.io/emissiongate](https://mohdjaved01.github.io/emissiongate/):
  - a quickstart that takes under 10 minutes, whose commands CI runs, and concepts;
  - a configuration reference generated from the schemas, a policy cookbook whose recipes are tested, and plan-JSON recipes;
  - the security model, data handling and methodology;
  - a compatibility matrix, an upgrade guide and troubleshooting.
- [x] **[Example repositories](EXAMPLES.md):** minimal, monorepo, plan-JSON with an existing pipeline, and fork PRs. *(The job for forks has not run on a real fork: that needs a second account.)*
- [ ] **Design-partner pilot.** *The [guide](PILOT.md) and `emissiongate evidence summary` (ADR-0065) are ready. The owner has to find the organisations.* Two or three organisations, for four to six weeks: first as a
  non-blocking check, then as a required one. Measure:
  - install time;
  - false positives;
  - the acknowledgement rate;
  - suggestions applied;
  - kgCO2e/yr proposed and kgCO2e/yr merged, reported separately.
- [x] **Go/no-go** against the exit criteria below. *29 Dec: [no](#where-we-stand).*

**Done when:** every 1.0 exit criterion is met.

## E11 — Sweep on real data (1.x)  `[ ]`

- [x] **Connectors behind protocols.** *(ADR-0069: files, which the customer fetches. CloudWatch and Prometheus are built. Azure and Google Cloud wait for factors of these clouds. A bill is read only for its prices, ADR-0067.)*
  - Billing: AWS Data Exports (CUR 2.0), and FOCUS exports where the provider offers them.
  - Utilisation: CloudWatch, Azure Monitor, Google Cloud Monitoring, and Prometheus (DCGM for GPUs).
  - The customer stages the data in storage they control, or it is read through the read-only path
    from ADR-0019.
- [ ] **Identity.** *(ADR-0070: an [example role](../examples/aws/sweep-role.tf) that can only read, with a test. Not yet checked with IAM Access Analyzer: that needs an account.)* OIDC federation from CI to cloud roles scoped to repository, branch and environment.
  Ship a least-privilege read-only IAM policy and a Terraform module, validated with IAM Access
  Analyzer. No static keys.
- [x] **Resource-to-code mapping.** *(ADR-0067: the inventory is a plan of the default branch, made against real
  state, so no cloud ids are mapped. What is in a module gets a figure and no fix, ADR-0069.)* Ambiguity fails closed.
- [x] **Remove synthetic-only paths.** These are:
  - the `synthetic` checks in `tools/metrics.py`, `agents/collector.py` and `core/interventions.py`;
  - `WINDOW_END` in `orchestrator/machine.py`;
  - `prices_synthetic.json`.

  Replace them with data-origin provenance. Keep the synthetic estate and `make demo-offline score` as
  the regression suite.
- [x] **Live PRs (M8).** *(ADR-0068: `emissiongate deliver`. Not yet tried on a real repository.)*
  - GitHub App installation tokens with least privilege: contents and pull requests write, on selected
    repositories only.
  - A duplicate check, branch naming and labels; CODEOWNERS respected.
  - `sync-feedback` proposes suppressions by PR.
  - Opt-in per repository, a rate limit, quiet hours and an organisation's kill switch, from E5.
  - Gate 1 approval through a GitHub Environment with required reviewers, instead of `--approve`.
- [x] **Scheduling and resume.** *(ADR-0070)* Run from the customer's scheduler with the budgets from policy. Build
  `--resume`, the gap left in M6.
- [x] **Utilisation for the gate.** *(ADR-0069: both read the same files, one for each address.)* The sweep publishes per-address utilisation summaries to a trusted
  store, which the gate reads (E1 trusted configuration).
- [ ] **Model bake-off (M1.5).** *(ADR-0071: built, with an enterprise endpoint. A person has to run it.)* Run it before relying on LLM choices in production. Include enterprise
  endpoints if they are allowed.

**Done when:** a pilot runs the sweep on real data in a non-production account; precision is measured
against a human-labelled sample; no PR touches a protected resource; no role has a mutating permission.

## E12 — More platforms; optional GitHub App or hosted service (2.0)  `[~]`

- [x] **Other CI platforms.** A GitLab CI/CD component, an Azure DevOps extension, a Bitbucket Pipe and a
  Jenkins shared library. Each is a thin wrapper over the image plus an SCM adapter.
  *(29 Dec, ADR-0072 and ADR-0073: [one job that reads a plan](PIPELINES.md), with a template or example for each. On Azure DevOps and
  Bitbucket only named people can accept. Nobody has tried any of it on a real server.)*
- [ ] **Self-hosted GitHub App.** Webhook signature verification, installation tokens, the private key in
  KMS or a secret manager, organisation-wide policy, check runs. It supersedes ADR-0009.
  *(29 Dec, decided by the maintainer: not built. It needs a web server, which ADR-0009 rules out, and the Action works
  across an organisation without one. A pilot that needs it can reopen this.)*
- [ ] **Terraform Cloud and Enterprise run task.** It needs an HTTPS endpoint, so it comes with the App. *(29 Dec: not built, for the same reason.)*
- [ ] **Vendor-hosted service.** Only on pilot evidence, and only with:
  - tenant isolation and data residency;
  - SOC 2 Type II or ISO 27001;
  - a DPA and a subprocessor list;
  - SLOs and on-call.

## Quality gates for every phase

- `make lint test` is green. Tests come first for `core/`. Golden values move only with a methodology ADR.
- Run the invariant-reviewer after every phase, and the methodology-auditor after E3 or E4 changes to
  `core/`. Add a security-reviewer prompt in `docs/review/` for E1, E2 and E7 changes, then run
  `make agent-check`.
- Unit tests never touch the network (respx). Integration tests are marked. A nightly end-to-end run
  uses a test organisation with a human-owned App.
- CI enforces a test coverage floor. *(80% of the lines of `src/emissiongate`, decided in ADR-0021; `make test` enforces it since 31 Dec.)*
- Every superseded decision gets a new ADR.

## Definition of production-ready (1.0 exit criteria)

1. It installs from a signed release (wheel, image and action) on a clean machine, and consumers can
   verify the signatures, provenance and SBOM.
2. The gate never runs pull-request code outside a sandbox without network. It reads configuration,
   policy, factors and telemetry only from trusted sources. `tests/security/` passes, and the
   independent review has no open P0 or P1.
3. A required check cannot pass an increase above the threshold without an authorised human
   acknowledgement for that exact head commit.
4. Plan-JSON mode works with OpenTofu and Terraform plans. Modules and monorepos are supported. Coverage
   on the corpus meets the target and is shown in every comment.
5. Every published number carries the methodology version, factor version, tier, data origin and ledger
   reference. The methodology has been reviewed, and the golden tests pass.
6. Evidence is tamper-evident, replayable, and exportable to the customer's WORM storage.
7. The supply chain is in place: pinned dependencies and actions, SLSA provenance, SBOM, signatures, the
   Scorecard target, `SECURITY.md` and a working disclosure process.
8. `LICENSE`, `NOTICE`, third-party notices, contribution terms, the privacy statement and the
   procurement pack are published, and IP ownership is confirmed.
9. Performance budgets and runbooks are in place, and upgrades are documented.
10. At least two design partners have run it as a required check for four weeks. Their results are
    published, with proposed and merged savings reported separately.
11. `make demo-offline score` still passes, and the invariants in `AGENTS.md` describe the production
    product.
