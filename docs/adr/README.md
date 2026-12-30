# Architecture decision records

Short, immutable records. To change a decision, add a new ADR that supersedes the old one.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-deterministic-core.md) | The deterministic core computes every published number | accepted |
| [0002](0002-plain-state-machine.md) | Plain Python state machine, no agent framework | accepted |
| [0003](0003-no-apply-capability.md) | The agent has no capability to change infrastructure | accepted |
| [0004](0004-local-open-weight-llm.md) | Local open-weight LLM via Ollama (Qwen, Apache-2.0) | superseded by 0013 |
| [0005](0005-patch-templates.md) | Patch templates with parameters, not free-form HCL | accepted |
| [0006](0006-opentofu.md) | OpenTofu instead of Terraform CLI | accepted |
| [0007](0007-grid-intensity-tiers.md) | Grid intensity tiers: annual for totals, UK live/snapshot for time-shifting | accepted |
| [0008](0008-two-repositories.md) | Two repositories: the agent and the estate it changes | accepted |
| [0009](0009-local-runtime-only.md) | Local runtime only; no cloud deployment, server or dashboard | accepted; amended by 0018 |
| [0010](0010-rank-by-carbon.md) | Rank by carbon, report cost alongside | accepted |
| [0011](0011-github-httpx-rest.md) | GitHub via httpx REST, not PyGithub | accepted |
| [0012](0012-agents-md-canonical.md) | AGENTS.md is canonical; Codex is the primary development tool | accepted; primary tool amended by 0016 |
| [0013](0013-gpt-oss-runtime-model.md) | Runtime model: gpt-oss-20b, one resident model, two reasoning levels | accepted, pending bake-off |
| [0014](0014-offline-provider-mirror.md) | Offline OpenTofu provider mirror | accepted |
| [0015](0015-pr-gate-in-ci.md) | PR gate runs in CI on the infrastructure repo, deterministic, human-acknowledged | accepted; amended by 0018 |
| [0016](0016-claude-code-builds-submission.md) | Claude Code builds the submission; the repository stays Codex-ready | accepted |
| [0017](0017-native-windows-build-linux-ci-referee.md) | Build on native Windows; Linux CI is the referee | accepted; amends 0016 (environment) |
| [0018](0018-customer-run-plugin.md) | Customer-run plugin: CLI, image, GitHub Action, plan-JSON mode; no hosted service in v1 | accepted; amends 0009, 0015 |
| [0019](0019-telemetry-read-path.md) | Telemetry and billing read from customer-staged exports in v1 | accepted |
| [0020](0020-invariants-for-customer-data.md) | Invariants for customer data, CI egress and short-lived credentials | accepted; amends AGENTS.md invariants |
| [0021](0021-support-matrix-and-compatibility.md) | Support matrix, compatibility contract and v1 targets | accepted |
| [0022](0022-gate-fails-closed-when-it-cannot-trust-its-result.md) | The gate fails closed when it cannot trust or read its own result | accepted; clarifies invariants 6 and 14 |
| [0023](0023-screen-reads-hcl-with-its-own-fail-closed-reader.md) | The safety screen reads HCL with its own fail-closed reader and an allowlist | accepted |
| [0024](0024-sandboxed-planning-environment-and-offline-provider.md) | Sandboxed planning: an allowlisted environment and a gate-generated offline provider | accepted; amends 0023 |
| [0025](0025-untrusted-planning-runs-with-no-network-as-a-sandbox-user.md) | Untrusted planning runs with no network, as a dedicated user with no privileges | accepted |
| [0026](0026-data-ships-inside-the-package.md) | Factors, default policy and other inputs ship inside the package | accepted; amends 0014 |
| [0027](0027-dependencies-are-locked-with-hashes.md) | Python dependencies are locked with hashes and installed with pip | accepted |
| [0028](0028-the-container-image.md) | The container image: pinned inputs, no network, no privileges | accepted |
| [0029](0029-a-missing-price-does-not-withhold-carbon.md) | A missing price does not withhold the carbon figure | accepted |
| [0030](0030-the-github-action.md) | The GitHub Action: one Action, two commands, each in the locked-down image | accepted |
| [0031](0031-plan-json-mode.md) | The gate reads plans the customer already makes | accepted |
| [0032](0032-one-scm-interface-and-annotations.md) | One SCM interface, GitHub Enterprise, and annotations on changed lines | accepted |
| [0033](0033-consumer-configuration.md) | A strict configuration file that says only what differs | accepted |
| [0034](0034-local-use.md) | The gate before a push: same check, trusted inputs, informs by default | accepted |
| [0035](0035-release-pipeline.md) | Releases: one tested image, signed by the workflow that built it | accepted |
| [0036](0036-every-instance-type-ccf-knows.md) | Every instance type CCF knows, and a separate rule for what may be proposed | accepted |
| [0037](0037-a-corpus-of-plans-from-public-modules.md) | A corpus of plans from public modules, and following a group to its template | accepted |
| [0038](0038-what-a-resource-runs.md) | What a resource runs: several types, several groups, and managed services | accepted; amends 0031 (Multi-AZ, mixed groups) |
| [0039](0039-several-projects-in-one-pull-request.md) | Several projects in one pull request, and regions from variables | accepted |
| [0040](0040-an-editor-on-our-own-reader.md) | HCL is edited where our own reader found it | accepted |
| [0041](0041-the-methodology-has-a-version-and-a-scope.md) | The methodology has a version and a written scope | accepted |
| [0042](0042-a-range-from-the-other-published-values.md) | Each figure has a range from the other published values | accepted |
| [0043](0043-prices-from-the-customers-own-files.md) | Prices come from the customer's own files | accepted |
| [0044](0044-where-grid-factors-come-from.md) | Where grid factors come from, and who notices a change | accepted |
| [0045](0045-predictions-are-compared-with-telemetry.md) | The gate's predictions are compared with telemetry after deploy | accepted |
| [0046](0046-our-figure-beside-aws-own.md) | Our figure for a bill beside AWS's own report | accepted |
| [0047](0047-an-organisations-policy-can-only-get-stricter.md) | An organisation's policy can only get stricter, and a policy can be tested | accepted |
| [0048](0048-who-may-accept-an-increase.md) | Who may accept an increase | accepted |
| [0049](0049-break-glass.md) | Break-glass, for the people a policy names | accepted |
| [0050](0050-coverage-and-suppressions.md) | A policy can ask for coverage, and a suppression ends | accepted |
| [0051](0051-what-the-sweeps-model-may-see.md) | What the sweep's model may see, and where it may run | accepted |
| [0052](0052-evidence-of-a-run.md) | The evidence of a run: a chained ledger and one file to sign | accepted |
| [0053](0053-a-result-can-be-made-again.md) | A result can be made again from what the run recorded | accepted |
| [0054](0054-names-in-evidence.md) | Names in evidence, and how long it is kept | accepted |
| [0055](0055-known-weaknesses-and-exceptions-that-end.md) | Known weaknesses are looked for each week, and an exception ends | accepted |
| [0056](0056-licences-of-what-we-ship.md) | Which licences the packages we ship may have | accepted |
| [0057](0057-rules-for-main-and-release-tags.md) | Rules for `main` and for release tags, with one maintainer | accepted |
| [0058](0058-contributors-sign-off-their-commits.md) | Contributors sign off their commits | accepted |
| [0059](0059-notices-of-the-go-code-in-the-image.md) | The image carries the notices of the Go code in its binaries | accepted |
| [0060](0060-github-api-behaviour-and-errors.md) | How the gate behaves when GitHub does not, and what its errors are called | accepted |
| [0061](0061-logs-metrics-and-opentelemetry.md) | Logs without names, metrics from the evidence, OpenTelemetry as a file | accepted |
| [0062](0062-speed-and-size.md) | How long a check may take, and how large a plan may be | accepted |
| [0063](0063-upgrades.md) | The version before stays readable | accepted |
| [0064](0064-a-documentation-site-and-examples.md) | A documentation site that loads nothing from elsewhere, and examples made from this repository | accepted |
| [0065](0065-the-numbers-of-a-pilot.md) | The numbers of a pilot come from the evidence, without names | accepted |
| [0066](0066-compare-with-what-merging-gives.md) | The target branch is compared with what merging gives | accepted |
| [0067](0067-the-sweep-reads-a-plan.md) | The sweep reads a plan, the metrics and the prices | accepted |
| [0068](0068-the-sweep-delivers-in-a-step-of-its-own.md) | The sweep's pull requests are opened by a step of its own | accepted |
| [0069](0069-loads-by-address-from-files.md) | Loads are found by address, and come from files the customer fetched | accepted |
| [0070](0070-resume-and-the-sweep-on-a-schedule.md) | A stopped sweep can go on, and a schedule can start one | accepted |
| [0071](0071-a-companys-model-endpoint-and-the-bake-off.md) | A company's own model endpoint, and a bake-off to choose the model | accepted |
| [0072](0072-the-gate-as-one-job-gitlab-and-jenkins.md) | The gate as one job, for GitLab and Jenkins | accepted |
| [0073](0073-azure-devops-and-bitbucket-with-named-people.md) | Azure DevOps and Bitbucket, where only named people accept | accepted |
| [0074](0074-the-us-grid-by-subregion-in-the-range.md) | In the US, the range also covers EPA's value for the smaller part of the grid | accepted |
