# Threat model — the PR gate

Scope: `emissiongate gate` running in an infrastructure repository's CI on pull requests (ADR-0015,
ADR-0018). The sweep runs on a maintainer's machine or scheduler against the customer's own data and is
covered by E11, except for what its model may see (B6) and the evidence it leaves (B7). Review this document at every release; a change to a trust boundary needs an
update here in the same pull request.

Status: first version 25 Oct 2026, last updated 26 Dec 2026, for E1, E5 and E6 in
[ENTERPRISE_READINESS.md](ENTERPRISE_READINESS.md). **Not yet independently reviewed.**

## Assets

| Asset | Why it matters |
|---|---|
| Integrity of the check result | A required check that a PR author can turn green defeats the gate. |
| Tokens on the runner | The Actions `GITHUB_TOKEN` can write comments; an App token can do more. |
| The runner | Code execution on it reaches the token, the cache and anything else the job can see. |
| Customer telemetry and billing summaries | Confidential; they also drive observed-utilisation figures. |
| Evidence (ledger, prediction, comment) | The audit trail of what was decided and who accepted an increase. |

## Actors

| Actor | Can |
|---|---|
| PR author with write access | push commits and branches, edit any file in the PR tree, set commit metadata (author and committer dates), add labels, review others' PRs |
| Fork contributor | edit any file in the PR tree; no secrets, read-only token on `pull_request` |
| Reviewer / maintainer | review, label, approve, merge; edit policy through reviewed PRs |
| Compromised dependency | run code inside the engine process or OpenTofu (Python package, provider binary, action) |

## Trust boundaries

```mermaid
flowchart LR
  subgraph U["Untrusted"]
    T["PR tree<br/>*.tf, any file"]
    TXT["PR text<br/>labels, comments, reviews"]
  end
  subgraph TR["Trusted"]
    CFG["Config<br/>package defaults, action inputs,<br/>base commit, org repo"]
    ENG["Engine<br/>pinned image or package"]
    TOFU["OpenTofu + vetted<br/>provider mirror"]
  end
  SCM[("SCM API")]
  T -->|"B1 tree export + screen"| ENG
  CFG -->|"B2 settings"| ENG
  ENG -->|"B3 plan (sandbox mode)"| TOFU
  TXT -->|"B4 acknowledgement"| ENG
  T -.->|"B6 names, tags"| LLM["Local model<br/>sweep only"]
  ENG -->|"B5 comment, check"| SCM
  ENG -->|"B7 evidence"| STORE[("The customer's<br/>archive")]
```

## Threats and controls (STRIDE per boundary)

Status: **built** (the control exists and the named tests prove it), **later** (named phase), **open**.

IDs are stable: give a new threat the next number in its table, and never reuse one. A built control
names its tests as `file::function`. `tests/security/test_threat_model.py` fails when a built control
has no test, when a named test does not exist or is not in the CI run, and when a security test file
proves nothing listed here. CI runs them all inside the sandbox, and a skipped test fails the run.

### B1 — PR tree → engine

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B1.1 | `git archive` honours the PR's own `.gitattributes` (`export-ignore`, `export-subst`), so the planned tree differs from the commit | T | Export from tree objects with `git ls-tree` + `git cat-file --batch`; check the exported file list equals the tree | built | `test_tree_export.py::test_gitattributes_cannot_hide_or_rewrite_files` |
| B1.2 | Symlink in the tree points outside the checkout (`/proc/self/environ`, `~/.ssh`) and is read at plan time | I | Symlinks and submodules are never exported; one in, or in place of, a changed project's code makes it "not evaluated" | built | `test_tree_export.py::test_symlink_entries_are_refused_on_any_platform`<br>`test_tree_export.py::test_submodules_are_refused`<br>`test_tree_export.py::test_the_gate_never_plans_a_refused_tree`<br>`test_tree_export.py::test_a_project_replaced_by_a_link_is_not_a_project_removed` |
| B1.3 | HCL the screen does not read (`*.tf.json`, `*.tofu`, files in local module directories, auto-loaded `*.tfvars`) carries a data source or provider | E, I | Every file OpenTofu loads, in every directory, is read by `core/hclparse.py` and must pass the allowlist in `core/safety.py` (ADR-0023); a file the reader cannot read with certainty is refused | built | `test_screen.py::test_json_configuration_is_screened`<br>`test_screen.py::test_tofu_files_are_screened`<br>`test_screen.py::test_local_module_contents_are_screened`<br>`test_screen.py::test_auto_loaded_variable_files_are_screened`<br>`test_screen.py::test_unreadable_files_are_refused_not_skipped`<br>`test_tree_export.py::test_the_gate_never_plans_a_refused_tree` |
| B1.4 | The screen parses a file differently from OpenTofu (heredoc markers, comments inside strings, odd whitespace, JSON duplicate or comment keys), so a block OpenTofu plans is hidden from it | T, E | The reader errs towards code (earliest heredoc end, multi-line comments as newlines) and refuses control characters, lone carriage returns, Unicode line separators, BOMs and non-ASCII identifiers; cases are checked against the real `tofu` parser | built | `test_hcl_differential.py::test_reader_never_misses_a_block_tofu_sees`<br>`test_screen.py::test_heredocs_end_at_the_earliest_marker`<br>`test_screen.py::test_duplicate_json_keys_are_all_screened` |
| B1.5 | A `templatefile()` template calls `file()` on a path outside the configuration (templates see every function) | I | Templates are read and their calls screened; `templatefile` inside a template and `templatestring` are refused | built | `test_screen.py::test_template_contents_are_screened` |
| B1.6 | File functions read outside the configuration (`file("../../x")`, `~`, absolute paths), or through a path the screen cannot see (`file(var.p)` with a default or an auto-loaded `*.tfvars` value of `/proc/<ppid>/environ`) | I | File-family calls accept only a literal relative path, optionally `${path.module}/`-prefixed, after escapes are decoded; functions outside an allowlist of pure built-ins are refused (`pathexpand`, `abspath`, provider-defined functions, new ones); tofu runs in the sandbox (B3.4) | built | `test_screen.py::test_functions_cannot_read_outside_the_configuration`<br>`test_screen.py::test_calls_are_found_inside_strings_heredocs_and_json`<br>`test_screen.py::test_fileset_patterns_cannot_use_alternatives_or_dot_dot` |
| B1.7 | Plan-time network calls (data sources, `import` and `check` blocks, remote modules, custom endpoints, backends, state encryption key providers, an AWS provider that validates credentials or reads instance metadata) | I, E | The allowlist refuses them; the gate keeps the AWS provider offline (B3.3); only the AWS provider exists in the mirror; no credentials in tofu's environment; no network in the sandbox (B3.4) | built | `test_screen.py::test_blocks_outside_the_allowlist_are_refused`<br>`test_screen.py::test_module_sources_must_be_local_literals`<br>`test_screen.py::test_provider_settings_outside_the_allowlist_are_refused` |
| B1.8 | The PR commits a directory laid out as a bare git repository, with its own config. With `--estate-dir` at or below it, git uses that config, and reading a missing object runs a command from it, before the screen | E | Every git call sets `safe.bareRepository=explicit`, forbids fetching and all transports, and disables hooks and the file-system monitor, on the command line, which a repository's own config cannot override | built | `test_tree_export.py::test_a_planted_bare_repository_is_never_used`<br>`test_tree_export.py::test_every_git_call_is_hardened` |
| B1.9 | In a repository with several projects, only the code of the changed ones is screened. A module outside that code, a directory whose name differs in upper and lower case, or a named variable file reaches the plan unread | E, I | The screen reads the project's directory, every local module it reaches from there and its variable files; sources are literal, and a directory or variable file that is not in the commit exactly as written is refused; tofu runs in the sandbox (B3.4) | built | `test_screen.py::test_every_module_the_plan_reaches_is_screened`<br>`test_screen.py::test_a_module_directory_must_exist_as_it_is_written`<br>`test_screen.py::test_a_named_variable_file_is_screened_and_must_exist` |

### B2 — configuration → engine

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B2.1 | PR adds `.env` setting `EG_TOFU_BIN`, `EG_POLICY`, `EG_TOFU_PLUGIN_DIR`, etc.; the engine loads `.env` from its working directory | E, T | CI mode (`--ci`) never reads `.env` files; only the job's environment (set by the workflow) | built | `test_trusted_config.py::test_ci_mode_ignores_dotenv_and_policy_in_the_working_directory` |
| B2.2 | PR adds `policy.yaml` or `suppressions.yaml` at the working directory, raising thresholds | T | CI mode never reads policy from the working directory: action input (`EG_POLICY`), the base commit (`--config-from-base`), or the package default | built | `test_trusted_config.py::test_ci_mode_ignores_dotenv_and_policy_in_the_working_directory`<br>`test_trusted_config.py::test_the_gate_reads_policy_from_the_base_commit`<br>`test_publish.py::test_policy_comes_from_the_default_branch_checkout` |
| B2.3 | PR plants telemetry, prices, a provider mirror or a tofu data directory inside its tree | T, E | CI mode refuses any configured path inside the untrusted checkout | built | `test_trusted_config.py::test_every_trusted_path_is_refused_inside_the_tree`<br>`test_trusted_config.py::test_a_tofu_binary_inside_the_tree_is_refused`<br>`test_trusted_config.py::test_every_path_setting_is_a_trusted_path`<br>`test_trusted_config.py::test_ci_refusal_is_ledgered` |
| B2.4 | PR edits the workflow file itself (with `pull_request`, the workflow comes from the PR) | T | Branch ruleset with a required workflow from a protected location, or the org-level required workflow; documented in the reference setup | later (E2 recipe, E7 rulesets) | — |
| B2.5 | A newly published, malicious or broken release of a Python dependency is installed into the evaluate job, the publish job that holds the token, or CI, and its code runs | E, T | Every install uses the lock in `requirements/`: exact versions, `--require-hashes`, wheels only (no `setup.py` runs), the build backend included and builds not isolated, so nothing else is downloaded. A new version arrives only through a reviewed change to the lock. Not covered: `pip` itself, which comes with the runner's Python, and OpenTofu and the apt packages (residual risks) | built | `test_locked_dependencies.py::test_every_install_uses_the_lock`<br>`test_locked_dependencies.py::test_other_ways_to_install_are_refused`<br>`test_locked_dependencies.py::test_every_locked_file_has_a_hash`<br>`test_locked_dependencies.py::test_the_lock_satisfies_pyproject` |
| B2.6 | The container image is built from a replaced base image, OpenTofu binary or provider, or carries files from the build machine (`.env`, runs) | T, I | Base image pinned by digest; OpenTofu and the provider by SHA-256 per architecture; Python packages from the lock; the build context is an allowlist. The image has no `pip` and runs as a non-root user (ADR-0028). Not covered: `git` and what it needs, which come from Debian's signed repository at their current version | built | `test_image.py::test_the_base_image_is_pinned_by_digest`<br>`test_image.py::test_every_download_is_checked_by_sha256`<br>`test_image.py::test_no_build_frontend_is_downloaded`<br>`test_image.py::test_nothing_comes_from_another_image`<br>`test_image.py::test_the_build_context_is_an_allowlist`<br>`test_image.py::test_the_image_runs_as_a_non_root_user_without_pip` |
| B2.7 | A configuration with a misspelt key, a wrong type or an empty value, or an organisation's file that is missing, or that is a symlink, leaves a weaker default in force without anyone noticing; or a pull request supplies the organisation's file | T, R | One strict schema for `.emissiongate/config.yml` and the organisation's file; anything else is refused, evaluate stops and publish fails the check. Files can add protected and required tags, not remove them. The repository's file comes from the base commit or the default branch, and an organisation's file inside the checkout is refused. Every source is in the ledger (ADR-0033). Not covered: a repository that raises a threshold its organisation set (E5) | built | `test_trusted_config.py::test_config_yml_comes_from_the_base_commit_after_the_organisations`<br>`test_trusted_config.py::test_an_unusable_configuration_stops_the_gate`<br>`test_trusted_config.py::test_a_configuration_that_is_not_a_plain_file_is_refused`<br>`test_trusted_config.py::test_an_organisation_file_that_is_missing_is_not_ignored`<br>`test_publish.py::test_a_configuration_that_cannot_be_used_fails_the_check`<br>`test_action.py::test_an_organisation_configuration_in_the_pull_request_is_refused`<br>`test_action.py::test_publish_without_the_organisations_file_still_ends_in_a_check` |
| B2.8 | Someone checks another person's branch on their own machine, and the branch holds a `git.exe`, a `typer.py` or an `emissiongate/` folder that is run in place of the real one | E | `gate --local` reads no `.env` and refuses tool and data paths inside the repository; the hook starts Python isolated (`-I`); on Windows no program is looked up in the current directory (ADR-0034). Not covered: `python -m emissiongate` without `-I`, and the plan itself runs without CI's sandbox | built | `test_local.py::test_nothing_in_the_repository_is_run`<br>`test_local.py::test_programs_are_not_looked_up_in_the_current_directory`<br>`test_local.py::test_a_path_inside_the_repository_is_refused` |
| B2.9 | The published image is not what the pinned commit describes: someone moves a tag, pushes an image from another branch or a laptop, or a release names an outdated one | T, S | The Action takes an image only by the digest in its own commit's `image.lock`, and only if both that file's hash and the image's own label fit the commit's files; else it builds. `image.yml` publishes from `main` only, what it tested, with signed provenance; `release.yml` verifies that and refuses parts that do not agree (ADR-0035). Not covered: someone who can write to `main` or push a `v*` tag (E7) | built | `test_release.py::test_the_action_uses_the_published_image_only_for_the_same_files`<br>`test_release.py::test_the_hash_covers_what_the_image_is_built_from`<br>`test_release.py::test_only_main_publishes_an_image_and_it_is_the_one_that_was_tested`<br>`test_release.py::test_a_release_needs_parts_that_agree`<br>`test_release.py::test_a_release_checks_first_and_each_job_can_do_only_its_part` |
| B2.10 | A repository's own file loosens what its organisation set: a higher threshold, `neutral` for what was not evaluated, a lower assumed load, people for break-glass, or a list of projects that leaves code out | T, E | The organisation's values are limits; a file that goes past one is refused and the check fails; changed code of no listed project is not evaluated (ADR-0047) | built | `test_trusted_config.py::test_a_list_of_projects_hides_nothing_from_the_organisation`<br>`test_trusted_config.py::test_an_unusable_configuration_stops_the_gate`<br>`test_consumer_config.py::test_a_repository_cannot_loosen_what_its_organisation_set` |

### B3 — engine → OpenTofu (sandbox mode)

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B3.1 | Provider or tofu bug exploited by crafted HCL | E | Vetted mirror only; plan-only subcommands; no credentials in env | built | `test_plan_only.py::test_only_plan_subcommands_can_start`<br>`test_plan_only.py::test_plans_use_the_local_mirror_and_never_refresh` |
| B3.2 | Tofu reads secrets from the environment, or the runner changes what it does (`TF_CLI_ARGS*`, `TF_VAR_*`, a CLI config with credentials or a network mirror, `~/.aws`) | I, T | Environment allowlist (`PATH`, locale, the variables Windows needs); home, temp and XDG directories point at an empty per-workspace directory; an empty generated CLI config (ADR-0024) | built | `test_sandbox.py::test_tofu_inherits_only_the_allowlist`<br>`test_sandbox.py::test_home_and_cli_config_are_empty_and_outside_the_configuration` |
| B3.3 | The PR's provider configuration contacts AWS while planning (credential validation, account lookup, instance metadata, the runner's credential chain) | I | The gate writes an override that sets dummy keys and the `skip_*` flags on every root `provider "aws"`; the screen refuses any file setting values that would undo them, root `configuration_aliases` (an alias the override cannot reach), and provider blocks outside the root that do not carry them; as defence in depth tofu's environment has dummy AWS keys and the metadata service disabled, so a configuration the override misses still finds no real credentials | built | `test_screen.py::test_a_provider_written_for_real_aws_passes_and_gets_the_override`<br>`test_screen.py::test_no_file_may_undo_an_offline_flag`<br>`test_screen.py::test_root_configuration_aliases_are_refused`<br>`test_gate_scenarios.py::test_provider_written_for_real_aws_plans_offline` |
| B3.4 | Tofu reaches the network or writes outside its workspace | I, T | Read-only inputs, data and home directories outside the checkout (`test_sandbox.py`); the evaluate step runs in `scripts/sandbox.sh` (ADR-0025): bubblewrap with new network, mount and PID namespaces, only loopback, only `/usr`, `/etc`, `/opt` and the granted trees visible, private `/tmp` and `/run`, a dedicated user with no groups, no capabilities and `no_new_privs`, write access only to a fresh runs directory; `check_sandbox.py` proves this before the gate runs, and CI also runs it outside the sandbox to show that most of its probes can fail | built | `test_plan_only.py::test_a_sandbox_workspace_has_read_only_inputs`<br>`test_plan_only.py::test_the_gate_plans_in_sandbox_mode`<br>`test_workflows.py::test_evaluate_plans_only_inside_the_sandbox`<br>`test_workflows.py::test_isolation_is_proved_before_untrusted_code_runs` |
| B3.5 | Code execution through a tofu or provider bug reaches the runner user's powers (docker socket, sudo, `/proc` of the runner's worker, its files) or a host service over a unix socket (systemd-resolved for DNS, dbus) | E, I | A different user with no groups or capabilities, in its own mount and PID namespaces: host sockets, runner files and runner processes are not visible; every sandbox process dies with the step | built | `test_workflows.py::test_isolation_is_proved_before_untrusted_code_runs`<br>`test_workflows.py::test_sandbox_script_drops_groups_privileges_and_network` |
| B3.6 | The sandbox plants a symlink in its output to a runner file (`/proc/self/environ`, credentials), and the upload step, running as the runner user, publishes it | I | `scripts/collect.sh` copies only plain files with one link into a fresh directory after every sandbox process is dead; only that directory is uploaded | built | `test_collect.py::test_links_and_special_files_are_refused`<br>`test_workflows.py::test_evaluate_plans_only_inside_the_sandbox` |
| B3.7 | A plan file (plan-JSON mode) is not what it seems: another format version, a state file, a plan that failed or covers only part of the change, a huge or malformed document, an attribute that is not known. Read leniently, any of these can look like "no change" | T, D | The mode runs neither OpenTofu nor any code from the pull request. A strict reader (`core/planjson.py`): 64 MiB, one JSON object, no repeated keys, `format_version` 1.x, errored plans refused, incomplete ones too when the plan says so (OpenTofu's `-target` plans do not: residual risks), unknown actions refused; a refused plan is "not evaluated", and an unknown attribute makes its resource "not quantified". In CI the file must be outside any checkout, so a pull request cannot commit one (B2) | built | `test_plan_input.py::test_a_plan_over_the_size_limit_is_refused`<br>`test_plan_input.py::test_other_format_versions_are_refused`<br>`test_plan_input.py::test_a_plan_that_does_not_cover_everything_is_refused`<br>`test_plan_input.py::test_a_state_file_is_not_a_plan`<br>`test_plan_input.py::test_a_malformed_change_refuses_the_plan`<br>`test_action.py::test_a_plan_inside_a_checkout_is_refused`<br>`test_gate_plan_mode.py::test_ci_refuses_a_plan_the_pull_request_could_have_committed` |
| B3.8 | A plan holds secrets in plain text (passwords, keys, variables), and they reach the comment, the ledger, the log or the uploaded evidence | I | The reader's messages never quote the plan; the ledger gets its hash, size and versions; the result carries only the attributes it needs, and none that the plan marks sensitive; the Action mounts the file read-only into a container with no network and copies it nowhere; the example never uploads it | built | `test_plan_input.py::test_anything_else_is_refused_with_a_hint`<br>`test_plan_input.py::test_a_sensitive_value_is_never_used`<br>`test_plan_input.py::test_nothing_from_the_plan_is_in_a_repr`<br>`test_action.py::test_plans_are_mounted_read_only_and_never_copied`<br>`test_workflows.py::test_the_plan_json_example_keeps_the_plan_on_the_runner`<br>`test_gate_plan_mode.py::test_nothing_secret_from_the_plan_is_written` |

### B4 — PR text → acknowledgement

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B4.1 | Acknowledgement carries over to a later push by backdating the new commit's committer date (the old check compared label time with commit time) | S, T | Bind the acknowledgement to the head SHA: a pull-request review whose `commit_id` equals the head SHA | built | `test_acknowledgement.py::test_a_review_on_an_older_commit_does_not_carry_over` |
| B4.2 | A user without write access (or a bot) acknowledges | S, E | Reviewer must be a `User` with `write`, `maintain` or `admin` permission, checked server-side | built | `test_acknowledgement.py::test_reviewer_without_write_access_cannot_accept`<br>`test_acknowledgement.py::test_bot_review_is_not_an_acknowledgement` |
| B4.3 | A bot or triage-role user adds the label and someone's unrelated review completes it | S | The latest label event's actor must be a `User`, and the same person must give the head-commit review | built | `test_acknowledgement.py::test_label_added_by_a_bot_is_not_an_acknowledgement`<br>`test_acknowledgement.py::test_label_and_reason_must_come_from_the_same_person` |
| B4.4 | PR author acknowledges their own increase | R | Separation of duties, on by default for production and for resources without a readable `Environment` tag; named users and teams (ADR-0048) | built | `test_publish.py::test_in_production_the_author_cannot_accept`<br>`test_publish.py::test_a_team_must_accept` |
| B4.5 | SCM API error while checking | D | Fail closed: no acknowledgement; the check stays failing; the error is ledgered | built | `test_acknowledgement.py::test_permission_api_failure_fails_closed`<br>`test_publish.py::test_acknowledgement_api_failure_keeps_the_check_failing` |
| B4.6 | Break-glass is used by someone it is not for, or is mistaken for a normal acceptance | S, R | Off until a policy names people; the same label, review, commit and permission checks; shown and recorded as break-glass; never for a result that was not evaluated (ADR-0049) | built | `test_publish.py::test_break_glass_is_not_for_everyone`<br>`test_publish.py::test_break_glass_is_recorded_and_shown`<br>`test_publish.py::test_break_glass_does_not_pass_what_was_not_evaluated` |
| B4.7 | An evaluation leaves out a resource's environment, or says it is not known, to avoid the rules for production | T | What is not known is covered by every rule; its savings offset nothing (ADR-0047) | built | `test_publish.py::test_leaving_out_the_environment_never_helps`<br>`test_approval.py::test_an_environment_nobody_can_read_counts_everywhere_but_never_offsets` |

### B5 — engine → comment and check

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B5.1 | Untrusted text (addresses, attribute values, tofu errors, reasons) injects Markdown or HTML, `@mentions` or links into the comment | T, S | Escape for Markdown and HTML, neutralise mentions and autolinks, cap length; code spans and fences sized to their content; attribute values validated before display | built | `test_output_escaping.py::test_unquantified_address_and_reason_are_escaped`<br>`test_output_escaping.py::test_tofu_errors_and_notes_are_escaped`<br>`test_output_escaping.py::test_acceptance_reason_is_escaped_and_capped`<br>`test_output_escaping.py::test_attribute_values_are_validated_before_display` |
| B5.2 | A diff in a suggestion closes its code fence early | T | Fence longer than any backtick run in the diff | built | `test_output_escaping.py::test_diff_cannot_close_its_fence` |
| B5.3 | Silent partial coverage reads as "all good" | R | Every comment states resources seen, quantified, not quantified and not carbon-relevant | built | `test_output_escaping.py::test_every_comment_states_coverage` |
| B5.4 | Token with more permission than needed | E | Per-job `permissions`; the evaluate job has `contents: read` only; the publish job has `checks: write`, `pull-requests: write` and reads | built | `test_workflows.py::test_estate_workflows_grant_nothing_by_default`<br>`test_workflows.py::test_publish_job_never_runs_pull_request_code`<br>`test_workflows.py::test_evaluate_job_has_no_token_and_cannot_write` |
| B5.5 | Plan-time code reads the token from the gate process or its parent | I, E | Two-step gate: evaluate runs with no token at all; publish never runs PR code (`workflow_run`, definition from the default branch) | built | `test_workflows.py::test_evaluate_job_has_no_token_and_cannot_write`<br>`test_workflows.py::test_publish_job_never_runs_pull_request_code`<br>`test_workflows.py::test_no_pull_request_target` |
| B5.6 | A PR edits the evaluate workflow (a `pull_request` run uses the PR's own workflow files) and uploads a forged `evaluation.json`, e.g. with no projections | T, E | Publish runs only for `workflow_run.path` = the evaluate workflow, and fails the check closed when the PR changes anything under `.github/` (or more files than it can list) | built | `test_publish.py::test_pr_that_can_rewrite_its_evaluate_job_fails_closed`<br>`test_workflows.py::test_publish_job_never_runs_pull_request_code` |
| B5.7 | A second PR with the same head commit (into another branch, or with its own workflow files) writes the latest check run on that commit, which branch protection on the first PR reads | T, E | Every open PR on the commit (`commits/{sha}/pulls`, plus the artefact's PR) must target the trusted default branch and leave `.github/` unchanged; otherwise the check fails closed | built | `test_publish.py::test_pr_targeting_another_branch_fails_closed`<br>`test_publish.py::test_another_open_pr_on_the_commit_can_spoil_the_check` |
| B5.8 | A forged `evaluation.json` claims an acceptance, targets another PR or commit, or hides a figure as NaN, Infinity or a negative value | T, S, E | Size cap; strict schema; non-finite, out-of-range and negative figures refused, also when written as text; cost is shown as given and decides nothing; bound to the event's head SHA and repo; PR head confirmed via the API or nothing is published; status re-derived in `core/verdict.py` with the default branch's policy; acceptance never read from the artefact | built | `test_publish.py::test_status_and_net_are_rederived_from_projections`<br>`test_publish.py::test_invalid_evaluation_fails_closed_without_a_comment`<br>`test_publish.py::test_malformed_and_oversized_artefacts_are_refused`<br>`test_publish.py::test_non_finite_or_negative_figures_are_refused`<br>`test_publish.py::test_cost_and_energy_figures_must_be_real_numbers`<br>`test_publish.py::test_pr_whose_head_moved_gets_nothing_published`<br>`test_publish.py::test_acknowledgement_is_looked_up_by_the_publisher` |
| B5.9 | Artefact text (reasons, notes, addresses, run ids, SHAs, parameter keys) injects into the comment, the check summary or the privileged job log | T | Re-rendered from validated data with every string escaped; `energy_label` is one of two words; the artefact's `comment.md` is never read | built | `test_publish.py::test_artefact_identifiers_and_keys_are_inert`<br>`test_publish.py::test_comment_in_the_artefact_is_never_posted`<br>`test_publish.py::test_untrusted_text_in_the_evaluation_is_escaped`<br>`test_publish.py::test_job_log_cannot_receive_workflow_commands` |
| B5.10 | Comment spam or flooding | D | One sticky comment, idempotent upsert, found among all the PR's comments | built | `test_publish.py::test_a_second_run_updates_the_one_comment` |
| B5.11 | A PR author without write access posts a comment with the gate's marker first, the gate writes its verdict into it, and the author, who can always edit their own comment, later makes it show a pass | T, S | The gate updates only a comment that starts with the marker and was written by its own login (`github-actions[bot]` for the Actions token); otherwise it posts a new one. Someone with write access can edit any comment (residual risks) | built | `test_publish.py::test_a_comment_planted_by_the_author_is_not_reused` |
| B5.12 | An author with write access pushes a branch, with no PR, whose own workflow has `checks: write` and creates `EmissionGate / carbon` = success on the PR's head commit | S, E | A dedicated GitHub App as the required check's source, or a push ruleset that restricts `.github/**`. Pinning the check to the GitHub Actions app does not help, because the forged run comes from the same app | later (E2 recipe, E7 rulesets) | — |
| B5.13 | A compromised dependency in the publish step sends the token, or the customer's figures, straight to a server of its own | I | In the Action, the publish container's network reaches only `api.github.com:443`, with no DNS and no access to the runner; a probe without the token proves it first, against a listener on the runner and the firewall's own counters (ADR-0030). It limits direct egress only: see the residual risks. The copied workflows do not have it | built | `test_action.py::test_publish_proves_the_restricted_network_before_it_uses_the_token`<br>`test_action.py::test_publish_never_puts_the_token_on_a_command_line` |
| B5.14 | The planning process, compromised, prints a workflow command such as `::set-output::` to choose what the next step uploads or reports, or plants a link in its output | I, T | In the Action, workflow commands are switched off around every container; the upload path is fixed before any container runs; outputs must match a pattern; `collect.sh` copies plain files only | built | `test_action.py::test_a_container_cannot_issue_workflow_commands`<br>`test_action.py::test_the_upload_path_is_fixed_before_any_container_runs`<br>`test_action.py::test_outputs_are_only_what_matches` |
| B5.15 | The token is sent to an address that someone else chose, through a file in a checkout or a crafted URL | I | The API's address comes only from `GITHUB_API_URL`, which the runner sets; a `.env` file sets only `EG_*` names; it must be https, a host and at most `/api/v3`; the publish network then allows only that host (ADR-0032) | built | `test_publish.py::test_a_token_is_not_sent_to_a_strange_address`<br>`test_trusted_config.py::test_a_dotenv_file_sets_only_emissiongates_own_settings`<br>`test_action.py::test_publish_refuses_an_api_address_that_is_not_githubs`<br>`test_action.py::test_publish_reaches_only_the_github_the_runner_is_on` |
| B5.16 | A forged evaluation puts a misleading annotation on a file or line of its choice, or hostile text in one | T, S | A location is used only when the platform's own diff lists that line as added; the figure comes from the validated projection; the text is plain, one line, without links or mentions | built | `test_publish.py::test_a_forged_location_gets_no_annotation`<br>`test_publish.py::test_annotation_text_is_plain` |
| B5.17 | A pull request breaks one project on purpose, so that a large increase in another one reads "not evaluated", which is neutral in some configurations, or is accepted together with something nobody has seen; or an evaluation has a figure for a project that it does not list | T, R | An increase over the threshold needs an acknowledgement also beside an unread project; an acknowledgement does not turn an unread project into a pass; every figure must belong to a listed project | built | `test_publish.py::test_a_broken_project_does_not_hide_an_increase_where_that_is_neutral`<br>`test_publish.py::test_accepting_an_increase_does_not_accept_what_nobody_has_seen`<br>`test_publish.py::test_invalid_evaluation_fails_closed_without_a_comment` |
| B5.18 | A token with a line break in it is quoted by the HTTP library's error, and reaches the ledger and the uploaded evidence | I | Such a token is refused by name; errors of the HTTP library give only their type | built | `test_publish.py::test_a_token_is_never_quoted_by_an_error` |

### B6 — repository text → the sweep's model

The gate has no model. The sweep's model chooses among allowed values and writes prose for a pull request.

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B6.1 | A tag, a name, a comment in the code or an error message instructs the model | T | Prompts hold no free text from a repository: known tag values, plain names, OpenTofu's own summaries (ADR-0051) | built | `test_prompt_injection.py::test_no_tag_value_reaches_the_prompt`<br>`test_prompt_injection.py::test_a_name_that_is_not_plain_is_never_sent`<br>`test_prompt_injection.py::test_an_error_gives_only_the_summaries_that_opentofu_has`<br>`test_prompt_injection.py::test_a_prompt_has_only_the_facts_it_is_known_to_have` |
| B6.2 | The model does what someone else wants | T, E | Only an allowed value of the candidate counts; anything else gives the rule-based choice | built | `test_prompt_injection.py::test_a_model_that_obeys_someone_else_changes_nothing` |
| B6.3 | The model's prose carries markup, links or mentions, or passes for a person's | S, T | Escaped, and labelled as written by a language model | built | `test_prompt_injection.py::test_what_a_model_writes_is_inert_and_labelled` |
| B6.4 | Prompts with resource names go to another machine | I | The policy names providers and hosts; proxies of the environment are ignored; `EG_LLM_PROVIDER=none` | built | `test_prompt_injection.py::test_no_prompt_goes_where_the_policy_does_not_say`<br>`test_prompt_injection.py::test_a_proxy_of_the_environment_never_gets_a_prompt` |

### B7 — a run → its evidence

Whoever reads the evidence later has only the files. How to sign and keep them: [EVIDENCE.md](EVIDENCE.md).

| ID | Threat | STRIDE | Control | Status | Tests |
|---|---|---|---|---|---|
| B7.1 | Someone changes, removes or inserts an event of the ledger after the run | T, R | Each row holds the hash of the one before; the last hash is in `evidence.json` (ADR-0052) | built | `test_evidence.py::test_ledger_verify_finds_an_edit`<br>`test_ledger.py::test_any_edit_is_found` |
| B7.2 | Someone changes, removes or adds a file of the run | T, R | `evidence.json` lists every file with its hash; `evidence verify` | built | `test_evidence.py::test_any_edit_of_a_run_is_found`<br>`test_evidence.py::test_a_directory_without_evidence_is_no_pass` |
| B7.3 | The stored figures, status or acceptance do not follow from what the run knew | T, R | `gate --replay` makes them again and allows no difference; with other factors or rules it refuses (ADR-0053) | built | `test_evidence.py::test_a_replay_finds_what_does_not_follow`<br>`test_evidence.py::test_a_replay_finds_an_acceptance_that_nobody_gave`<br>`test_evidence.py::test_a_replay_uses_the_policy_of_the_run`<br>`test_evidence.py::test_another_version_is_named_and_not_guessed` |
| B7.4 | The evidence carries secrets of the plan, or rates of the customer that it does not need | I | Facts by name, never the plan; only the prices that were used | built | `test_evidence.py::test_the_record_has_no_secret_and_no_price_that_was_not_used` |
| B7.5 | Names and reasons end up where nobody can delete them | I | A copy with pseudonyms, made with the customer's key; a known name that is left stops it (ADR-0054) | built | `test_evidence.py::test_a_copy_has_no_names_and_can_still_be_checked`<br>`test_evidence.py::test_a_name_in_an_unexpected_place_stops_the_copy`<br>`test_evidence.py::test_a_copy_is_not_made_of_what_was_changed_or_with_a_short_key` |
| B7.6 | Evidence made by someone else names a path outside its directory, and checking it reads that | I | Only plain names below the directory are read, and no links | built | `test_evidence.py::test_a_listed_path_never_leaves_the_directory` |
| B7.7 | What is signed was changed between publish and the signature | T | The Action's `evidence` command checks it first, with no token and no network, and hands on nothing if it differs. The example job has no right to write to the repository | built | `test_action.py::test_evidence_that_was_changed_is_not_handed_on`<br>`test_action.py::test_evidence_is_checked_without_a_token_or_a_network`<br>`test_workflows.py::test_the_evidence_example_signs_only_what_was_checked` |
| B7.8 | Someone rewrites the whole run and all its hashes | T, R | A signature and a store that nobody can delete from, both the customer's; an example workflow | open | — |

## Residual risks and assumptions

- **Token in the parent process (closed in the reference workflow, 19 Nov 2026).** Evaluate holds no
  token, and publish runs no PR code. It stays open for anyone using the single-job `gate --ci --post`,
  which now warns.
- **Numbers from a compromised evaluate job (open).** With the workflow files unchanged, the evaluate
  job runs only the engine and the screened plan. Publish re-derives the status but has to trust the
  projections. The sandbox (B3.4, B3.5) keeps code execution away from the runner and the network,
  but such code would run as the same user as the engine, so it could still forge the figures. The
  screen (B1.3 to B1.7) and the vetted mirror stop the known ways to get that far.
- **"Not evaluated" (policy, ADR-0022).** The shipped policy fails it. GitHub counts a
  `neutral` check as passing a required check, so a repository that sets
  `gate.not_evaluated_conclusion: neutral` lets a PR that trips the screen, or breaks its plan,
  merge without an acknowledgement. A policy without the key fails.
- **PRs that change `.github/`** always fail the check, including Dependabot action updates. A
  maintainer reviews and merges those on their own (bypass or a separate ruleset).
- **The engine is installed from `ref: main`** in both workflows. A release pin is an E2 item.
- **People with write access (open until E2/E7).** They can edit any comment, the gate's included (its
  edit history shows it), and can create a check run with the gate's name from a workflow on a branch
  they push (B5.12). Until the check has a source of its own, or `.github/**` is protected by a
  ruleset, the gate informs people who can write; it does not constrain them.
- **OpenTofu and apt packages are not pinned yet.** The evaluate job installs the newest OpenTofu
  release, `bubblewrap` and `acl`. The E2 image pins OpenTofu by checksum;
  the workflows still have to move to it.
- **What restricting egress cannot stop (the Action's publish step).** Malicious code in the publish
  container can still use GitHub's API itself as a way out, for example with a token of its attacker's,
  or write to the evidence artefact, which readers of the repository can download. The artefact download
  before it runs on the host, with the token and unrestricted network, in GitHub's own pinned action.
  Hash-locked dependencies (B2.5) and pinned inputs (B2.6) are what keep such code out.
- **The copied reference workflows** do not restrict the publish job's egress and run the engine from
  `main` unless it is pinned. The Action (ADR-0030) fixes both, and the demo estate uses it.
- In plan-JSON mode the customer's plan job is trusted. If it plans untrusted PR code with real
  credentials, that risk is theirs and outside EmissionGate's control; the recipes say so. Code that runs
  while that job plans can also change the plan it writes, or the evaluation after it, so whoever can
  make it plan their code can make the figure anything.
- An OpenTofu plan made with `-target` does not say that it is partial, so what it leaves out is missing
  from the result without a warning. The recipes say never to use it.
- **The `Environment` tag is written by the author of a change.** Someone who tags a production resource `dev` gets the rules for `dev`, and the reviewer sees the
  tag in the diff. A rule for a directory does not depend on it.
- **Separation of duties compares who opened the pull request with who accepts.** Two accounts of one person, or a push to someone else's
  branch, get past it. GitHub's *require approval of the most recent push* covers the second.
- **Evidence is only as good as where it is kept (B7.8).** Without a signature or a store of its own, someone who can replace the artefact can replace all of it. The example
  workflow signs and stores it, but has not been tried on a real bucket. The signature also covers what a compromised evaluate job would have written (see above).
- Hosted runners report no hardware counters; the gate's own energy is labelled "estimated".
- The independent security review required before 1.0 has not happened yet.
