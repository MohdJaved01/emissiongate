# Runbooks

What to do when something is wrong with the check. For organisations that use EmissionGate, and at the end of each part for the maintainers of this project. All
codes: [OPERATIONS.md](OPERATIONS.md#reasons). Something is wrong with this project's own security: [MAINTAINING.md](MAINTAINING.md#when-something-has-happened).

**First: can people still merge?** Until the cause is found, choose one, the mildest first:

1. For one urgent pull request: [break-glass](CONFIGURATION.md#break-glass), if your policy has it. It lets through a carbon result, not a refusal.
2. Take `EmissionGate / carbon` out of the required checks: *Settings → Rules*, or *Branches*. It still runs and still tells, and nothing waits for it.
   Do this **before** you disable a workflow: a required check that nobody sets blocks every pull request.
3. Write down when, and put it back afterwards. The pull requests merged in between have no verdict: run the check on them again if you need one.

## The check is red for everyone

Look at two or three pull requests that have nothing to do with each other. Do they have the same `reason`?

| Reason | Likely cause | Do |
|---|---|---|
| `configuration_refused` | the last change to `.emissiongate/config.yml`, or to the organisation's file. The check's text names the key | `emissiongate config validate .emissiongate/config.yml`, with `--org-config` for the other. Revert the change. In the organisation's file it stops **every** repository, so test it first: `emissiongate policy validate` |
| `untrusted_input` | the workflow was edited | compare it with the [example](../examples/workflows/emissiongate-gate.yml) |
| `plan_failed`, `unsafe_configuration` on all of them | the default branch itself does not plan | `emissiongate gate --local` on it, or `tofu plan`. The base is planned too, so a new pull request cannot repair it alone and stay green: a maintainer merges the repair |
| `plan_unusable`, `plan_missing` | the job that makes the plans | run it again, and read its log |
| `platform_unavailable`, `check_not_written` | GitHub, or its limits | [GitHub is down or limits us](#github-is-down-or-limits-us) |
| no reason, and the step itself failed | the image | [a broken image](#the-image-or-the-provider-mirror-is-broken) |
| `ack_required`, and all are real increases | a threshold was lowered, or the [factors changed](#new-factors) | read the figures; it may be right |

`evaluation_unusable` everywhere means that the first job fails or leaves no artefact. Its own log has the reason.

## New factors

**You use EmissionGate.** Factors change only with a version, never by themselves. After an update the same change can have another figure, and the changelog says so. Open pull requests get
the new figures when they run again. A result from before stays what it was: its evidence names the version of the factors, and `gate --replay` with the image named there gives it again. Do not compare
totals across such a change without saying it.

**You maintain this project.** Once a month a workflow opens an issue if a source has changed ([ADR-0044](adr/0044-where-grid-factors-come-from.md)).

1. Read what changed, at the source. A new processor or instance type is an addition. A changed value changes results.
2. Make the files again with `scripts/extract_factors.py`, from a named commit of the source. Never edit a value by hand (invariant 5).
3. `make test`. If a golden value moves: change `docs/METHODOLOGY.md` §6, write an ADR and have the `methodology_auditor` read it.
4. Run the corpus and the scenarios, and write the size of the difference in the changelog, under *Changed*. A changed value belongs in a minor version, not in a patch.

## The image or the provider mirror is broken

Signs: the step stops before anything is planned; `docker` cannot pull; "the provider mirror is missing"; the image's checksum does not fit.

1. **The Action cannot pull the published image.** It says so in a notice, builds the image itself and goes on, which takes some minutes. If that fails as well, the registry or Docker Hub is
   down: wait, or name a copy of the image in your own registry, by digest, as the input `image`.
2. **You mirror the image.** Compare its digest with the one in [image.lock](../image.lock) of the version you use.
3. **Provider or OpenTofu.** Both are inside the image, so they cannot fail alone. For the engine without the image: `make providers` again. The versions must be those of the
   [Dockerfile](../Dockerfile).
4. **It began with an update:** [take it back](#take-back-a-version).

**Maintainers:** the image itself is wrong → [a release is bad](MAINTAINING.md#a-release-is-bad). Never put another image under the same digest or tag.

## GitHub is down, or limits us

The gate waits up to four minutes and then stops with exit code 2. A required check stays as it was, or pending, so nothing passes by accident.

1. Look at [githubstatus.com](https://www.githubstatus.com). If GitHub is down, wait. Nothing is lost: the results are in the artefacts of the first job.
2. Afterwards run the failed publish jobs again. No new push is needed:

   ```bash
   gh run list --workflow emissiongate-publish.yml --status failure --json databaseId --jq '.[].databaseId' |
     while read -r id; do gh run rerun "$id" --failed; sleep 2; done
   ```

3. **It is only us, and the reason is a limit.** The workflow's token has 1,000 requests an hour for each repository, shared by all its workflows. `github.usage` in the ledger says how
   many are ours, about ten for each run. Look for another workflow that uses many. `report: check-run` saves the requests for the comment.
4. **HTTP 403 that is no limit:** the workflow's `permissions` were changed. Compare with the [example](../examples/workflows/emissiongate-publish.yml).

## A result is wrong

1. **Read what the figure is made of.** The comment names the resource, its load and whether that was observed or assumed. `emissiongate gate --replay` on the run's artefact shows whether the stored
   result follows from what the run knew. If it does, the question is what it knew.
2. Which kind is it?

   | What is wrong | Do |
   |---|---|
   | the load: assumed 50%, and yours is known | give the gate [telemetry](USING_THE_GATE.md#adding-the-gate-to-another-repository), or set the [range](CONFIGURATION.md) you expect |
   | the change is right and wanted | [accept it](USING_THE_GATE.md#turning-a-red-check-green), with the reason. That is not a false alarm |
   | a suggestion that does not suit | a [suppression](CONFIGURATION.md), with an owner and an end |
   | the size, number or hours of a resource were read wrongly | a bug. Go on with 3 |
   | a coefficient | see its [source](METHODOLOGY.md); each has one. Go on with 3 if ours differs from it |

3. Open an issue with the smallest code that shows it, made up and not your own. Your evidence has names of yours in it, so do not attach it.
4. Until it is fixed: accept the pull request with the issue's number as the reason, or raise the threshold for that part with a [rule](CONFIGURATION.md#rules-for-a-part).

**Maintainers:** a wrong figure is as serious as a security bug, because people decide by it. Write the test first, with numbers that can be checked by hand. Say in the changelog which results were wrong, by
how much and since when.

## Take back a version

**You use EmissionGate.**

1. In one pull request, put the older commit and version into **all** `emissiongate-*.yml` workflows.
2. Take out keys of `.emissiongate/config.yml` that came with the newer version, in the same pull request. The older version refuses a file with keys it does not know, which would make
   every check red.
3. The pull request changes `.github/`, so its own check fails. A maintainer merges it.
4. Results that the newer version left and nobody has published are refused as `evaluation_unusable`. Run the first workflow again on those pull requests.
5. Evidence of the newer version stays valid. Verify and replay it with that version.

**Maintainers:** a version and its tag cannot be taken back, and must not be. [A release is bad](MAINTAINING.md#a-release-is-bad) says what to do instead.
