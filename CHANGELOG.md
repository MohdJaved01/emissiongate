# Changelog

What changes for people who use EmissionGate. Versions follow [semantic versioning](https://semver.org);
before 1.0 a minor version may break things, and says so here. A release cannot be made without a section
in this file ([docs/RELEASING.md](docs/RELEASING.md)).

## [Unreleased]

### Security

- **On GitLab, `access: none` does not keep the plan from everybody**, as our page said. A CI/CD job can still get it with its job token, and a plan can hold passwords. [PIPELINES.md](docs/PIPELINES.md#gitlab) says which setting to change, or how to hand on a copy without the secrets. Nothing in the gate changes.

### Fixed

- **A run that ends in an unexpected error closes its ledger**, so its directory can be moved or removed on Windows. No event was lost: each is written at once.
- **`grid-snapshot` stops at an answer that it cannot use**, says why, and writes no file. Before, it accepted a week with missing hours, values that cannot be an intensity, two values for one half hour, and figures of another region. The snapshot in the package has none of these.

## [0.10.0]

### Changed

- **Figures in four US regions have a wider range.** Our figures use EPA's grid value for a large part of the US (the NERC region). For N. Virginia, Ohio, N. California and Oregon the range now also covers EPA's value for the smaller part (the eGRID subregion). In N. Virginia that is 26% lower, and in N. California 35%. No figure changes, and thresholds still use the figure only ([ADR-0074](docs/adr/0074-the-us-grid-by-subregion-in-the-range.md)). The methodology is version 1.3; runs of older versions can still be replayed.
- `gate --replay` refuses a run whose records name different versions of the factors or rules.
- If you set `EG_FACTORS_DIR`: the folder must now also have `egrid_grid.json`, or nothing is evaluated.

### Security

- **On GitLab, turn on *Skip branch pipelines for merge requests*** (since GitLab 19.2). Without it, everybody who may push can probably get past the gate with a green commit status of their own. This is from GitLab's source code, and not tried on a server ([PIPELINES.md](docs/PIPELINES.md#2-the-settings-of-the-project-with-the-infrastructure)). Nothing in the gate changes.

## [0.9.1]

### Changed

- The image has OpenTofu 1.13.14, which fixes [a way for a module from elsewhere to read files](https://github.com/opentofu/opentofu/security/advisories/GHSA-9jm2-7fph-28cr) while it is installed. EmissionGate was not affected: it refuses such modules before OpenTofu starts. If you run OpenTofu in your own plan job, update it there.

## [0.9.0]

### Added

- **GitLab and Jenkins**, as a first version: `emissiongate gate-job` is the whole gate in one job. It reads the plan that your pipeline has made, writes the comment and passes or fails. There is a [template for GitLab](examples/gitlab/templates/gate.yml) and a [shared library for Jenkins](examples/jenkins). Nobody has tried them on a real server yet ([PIPELINES.md](docs/PIPELINES.md)).
- **Azure DevOps and Bitbucket Cloud**, in the same way, with a [template](examples/azure-devops/gate.yml) and an [example](examples/bitbucket/bitbucket-pipelines.yml). Only people whom your policy names can accept an increase there.
- **`emissiongate plan-strip`** prints a plan without its secrets, for pipelines where others can download what a job leaves for the next. The gate reads it like the plan itself.
- With `EG_GITHUB_APP_ID`, the gate updates its own comment when its token is from a GitHub App of yours. Until now it wrote a new one each time.

### Changed

- The examples no longer show the plan in the job's log, which can have secrets. **If you copied one, add `> /dev/null` to its `tofu plan`** ([PLAN_JSON.md](docs/PLAN_JSON.md)).
- `users` in a policy may have a `.` in the name, as on GitLab.

## [0.8.0]

### Added

- **The sweep reads your own infrastructure**, as a first version: `emissiongate run --plan-json` takes what runs from a plan of the default branch, the load from your metrics and the cost from your prices. It writes a report and drafts as files ([SWEEP.md](docs/SWEEP.md#your-own-infrastructure)).
- **The sweep opens pull requests**, if the repository allows it in its configuration and a person approves: `emissiongate deliver`. An organisation can limit it or switch it off ([SWEEP.md](docs/SWEEP.md#open-the-pull-requests)).
- **`emissiongate sync-feedback`** says what became of them, proposes a suppression for each one that was rejected with a label, and fetches the gate's predictions for merged pull requests ([GATE.md](docs/GATE.md#7-calibration-loop--predict-on-the-pr-verify-after-deploy)).
- **Measured loads for resources in modules and in several projects**, for the gate and the sweep. A file is now named by the resource's address; the old names still work.
- **`emissiongate metrics`** writes the queries for CloudWatch and makes these files from its answers, or from Prometheus. It uses no network and no credentials ([METRICS.md](docs/METRICS.md)).
- **The sweep on a schedule.** The Action has the commands `queries`, `sweep` and `deliver`. There is an [example workflow](examples/workflows/emissiongate-sweep.yml), and an [example role](examples/aws/sweep-role.tf) that can only read ([SWEEP.md](docs/SWEEP.md#every-week-in-github-actions)).
- **`emissiongate run --resume`** goes on after a run that was stopped or killed.
- **The sweep can ask a model at your company's own endpoint**, with the OpenAI-compatible API, if your policy allows it ([SWEEP.md](docs/SWEEP.md#with-a-model)).
- **`emissiongate bakeoff`** compares models on twelve questions with known answers.

### Changed

- The methodology has version 1.2, for the sweep. In the gate one thing is new: a measured load needs 500 hours in which it is known, or the load is assumed ([METHODOLOGY.md](docs/METHODOLOGY.md#8-versions)).
- `EG_OPENAI_COMPAT_URL` is read only from the environment, not from `.env`.
- If the model runs on another machine, the sweep's report says that its energy is not measured, and gives no payback ratio.
- `run --mode live`, which was never built, is gone.
- The sweep's cost can be "unknown". In its files, `usd_synthetic_saved_yr` is now `usd_saved_yr`.
- The demo has no billing file any more. Run `emissiongate estate` again before the next `run`.

## [0.7.1]

### Security

- **A pull request from a branch that is behind its target got a wrong figure, and could pass although it should have asked.** The gate compared the target branch with the last commit of the pull request. What others had
  merged since the branch began counted as undone, so an increase that somebody else had merged hid one in the pull request. It worked the other way too: a decrease that others had merged showed up as an increase. Now the
  gate compares the target branch, as it is in the checkout, with the result of merging. All versions up to 0.7.0 are affected, if the gate makes the plans. With `gate --local` the figure was right. If you give the gate your own plans, it is right if they are of the merged code, as in our workflow for one plan, and not of the pull request's last commit ([PLAN_JSON.md](docs/PLAN_JSON.md)). **Until you update**, bring a
  branch up to date before you trust its figure, or turn on *Require branches to be up to date before merging*.

### Changed

- **The Action takes the target branch from the checkout**, and no longer the base commit in GitHub's event, which can be an old one. The checkout needs `fetch-depth: 0`, as our workflows have it. The input `base-sha` still works.
- **If you give the gate your own plans**, take the check from [our workflow](examples/workflows/emissiongate-gate.plan-json.yml) that the plan is of the merge of the right commit. A pull request with conflicts is "not evaluated" now.
  With Atlantis, run the server with `--checkout-strategy=merge` ([PLAN_JSON.md](docs/PLAN_JSON.md#atlantis)).
- Without the container, the gate needs git 2.41 or later.

### Added

- The reason `not_mergeable`: it is not known what merging the pull request gives, because of conflicts or because the checkout has only a part of the history. Our workflows have all of it.
- **`emissiongate evidence summary`** adds up the runs of a period for a [pilot](docs/PILOT.md): how often the gate asked, how often it had no result, and the kgCO2e proposed and merged, apart. It has numbers only, no names.
- **[A documentation site](https://mohdjaved01.github.io/emissiongate/)** with a [quickstart](docs/QUICKSTART.md), [troubleshooting](docs/TROUBLESHOOTING.md), a [policy cookbook](docs/POLICY_COOKBOOK.md), a
  [reference of every configuration key](docs/CONFIG_REFERENCE.md) and what it is [compatible](docs/COMPATIBILITY.md) with. It loads nothing from other hosts.
- **[Four example repositories](docs/EXAMPLES.md)** to look at or to copy.
- An editor that knows the configuration's schema now shows what each key means.

## [0.7.0]

### Security

- **A pull request that rewrote its own evaluate workflow could avoid the refusal** by naming another pull request in its result. The publish job then took it for a run that is stale and was green. No false result was
  published, and a required `EmissionGate / carbon` check stayed missing, so such a pull request could not be merged. With `report: comment`, an older comment could stay. The publish job now asks GitHub which pull requests are at the
  commit before it reads the result.
- A small evaluation file with millions of values could use up the memory of the publish job. It is refused, and the container has a limit of 3 GB.

### Added

- **A code for every reason** why there is no result: in the comment, the check, the evidence and the Action's new output `reason`. [What each one means](docs/OPERATIONS.md#reasons).
- **[Running EmissionGate](docs/OPERATIONS.md)** and **[runbooks](docs/RUNBOOKS.md)**: the check is red for everyone, GitHub is down, a result is wrong, a version has to be taken back.
- `EG_LOG=json`: each step as a line of JSON on standard error, without names, reasons or error texts.
- `evidence export` has metrics for each run, and `--format otlp` writes OpenTelemetry spans.
- A key of the configuration that gets a new name will go on working for a minor version, with a warning. There is none so far.

### Changed

- **The publish job ends with exit code 2 if GitHub did not take the result**, whatever the result is. Before, it was green if the check could not be written.
- **The gate waits when GitHub limits it**, as long as GitHub says and at most four minutes in a run. Before, a limit was an error at once.
- An unforeseen error is exit code 2. Before it was 1, which also means that the check fails.
- **Faster with several projects.** In CI, up to four projects are planned at the same time.
- **The suggestions that save most come first**, over all projects of a pull request. Before, each project was asked in turn, so a better one could be missing.
- A plan file may have 256 MiB (before: 64). A plan with 10,000 resources is read in seconds ([ADR-0062](docs/adr/0062-speed-and-size.md)).

### Fixed

- A comment or a check whose answer got lost was sent twice.
- An outage of GitHub while the pull request was read looked like a newer push: nothing was published, and the job was green.
- An error of the program could show the values of its variables in the log. Never seen with a token in it.
- The publish step refused the evaluation of a pull request with some thousand changed resources as too large.

## [0.6.2]

### Security

- **Update if you run EmissionGate outside the Action, on branches that others wrote.** A file in a repository could make `gate --local` and the pre-push hooks **create or replace files with your rights, which can lead to running code**, and send
  details of your machine (processor, memory, operating system, energy used) and your login name to any address. It could also replace the program's own power figure. The cause: CodeCarbon, the library that estimates the program's own
  energy, obeyed a `.codecarbon.config` in the working or home directory, and `CODECARBON_…` variables. All of these settings are now ignored. The sweep and `gate --ci` outside the Action were affected as well. The Action was not: its
  container does not start in the repository. In versions up to 0.6.1, look for that file before you run EmissionGate on somebody else's branch.
  [GHSA-p34r-wq29-xwmv](https://github.com/MohdJaved01/emissiongate/security/advisories/GHSA-p34r-wq29-xwmv)
- DuckDB no longer loads or downloads extensions when the sweep reads billing data. The gate never let it.

### Added

- **The image has the notices of the Go code** inside OpenTofu and the AWS provider, about 600 modules, in `/usr/share/doc/emissiongate/go-notices.txt`.
- Text by a language model in a pull request draft is marked for programs too, by `<!-- ai-generated:start -->` and `<!-- ai-generated:end -->`.
- **[A pack for security, privacy, legal and procurement teams](docs/compliance/README.md).** A draft: no lawyer has reviewed it.
- [How to contribute](CONTRIBUTING.md), with a sign-off on every commit, and [where to get help](SUPPORT.md).

## [0.6.1]

### Security

- **A link in a gate comment.** An address with a character before its scheme, such as `0https://…`, stayed a link that a pull request's author could put into the comment. Found by the new fuzz tests.
- **HTML in a gate comment.** Someone who could forge the evaluate job's result file could put an empty address in it and so get headings, links and mentions into the comment that the publish job posts. The check's
  result could not be changed that way. An empty value is now shown as `(empty)`.
- `GH-1`, addresses such as `a@-b.example` and formulas between `$` signs are plain text in comments too.
- The image is scanned before it is published, and each week after. Known vulnerabilities that are accepted for now are listed with a reason and a last day.
- The Action uses the newest versions of GitHub's artefact actions. The download now stops if a file's hash is not the one GitHub has. **Self-hosted runners need version 2.327.1 or later.**

### Fixed

- Ledger event numbers in comments, such as `#12`, no longer become links to issue 12 of your repository.
- `evidence verify` and `gate --replay` say that a file cannot be read, with exit 2, when a path is too long for Windows. They ended in a traceback, with the exit code for "changed".

## [0.6.0]

What a run leaves behind can be checked, made again, signed and kept ([EVIDENCE.md](docs/EVIDENCE.md)). Evaluate and publish must be the same version.

### Added

- **`evidence.json`** in every run: the hash of everything it left, of the plans it read, and the image that ran. `emissiongate evidence verify` finds any difference.
- **A chained ledger.** `emissiongate ledger verify` finds a changed, removed or inserted event.
- **`emissiongate gate --replay DIR`** makes a stored result again, to the last digit, from the new `inputs.json`. That file has the facts behind the figures and the prices that were
  used, never the plan.
- **`emissiongate evidence export`** gives JSON Lines for a log system, with every acceptance and every use of break-glass.
- **`emissiongate evidence pseudonymise`** makes a copy without names and reasons, for storage that nobody can delete from.
- In the Action: `command: evidence`, `pseudonym-key` and `retention-days`. An example workflow signs the evidence and stores it in S3 with Object Lock. **It has not been tried on a real
  bucket yet.**

### Changed

- The artefact of publish now has a copy of the evaluation in `evaluation/`.
- `calibrate` and `reconcile` need a new directory for `--out`. They used to add to the ledger that was there.
- `emissiongate ledger verify` cannot check ledgers of 0.5.0 and before: they have no chain.

## [0.5.0]

A policy can say who accepts an increase, and an organisation's policy holds in every repository. Evaluate and publish must be the same
version.

### Added

- **Who may accept.** A policy can ask for someone other than the author, named people or teams, a ticket, and a longer reason
  ([how](docs/CONFIGURATION.md#who-may-accept)). Teams need the new input `members-token`.
- **Rules for a part.** Lower thresholds and other people for an environment or a directory ([how](docs/CONFIGURATION.md#rules-for-a-part)).
- **Break-glass** for the people a policy names. The comment, the check and the ledger show that it was used.
- **`gate.min_coverage`**: a change with too few figures counts as not evaluated.
- **`emissiongate policy test`** tries a policy on made-up changes, and `policy validate` checks an organisation's file or a whole `policy.yaml`.
  [`examples/policies/`](examples/policies/) has three to start from.
- For the sweep: `EG_LLM_PROVIDER=none`, and the policy says which model provider and which machine may be asked.

### Changed

- **In production the author can no longer accept their own increase**, and neither where a resource has no readable `Environment` tag. If you work alone,
  [replace the rule](examples/policies/one-person/config.yml).
- **A repository can no longer raise what its organisation set.** Add `limits` to the organisation's file to leave room.
  Changed code that its list of projects leaves out is then "not evaluated".
- A reason needs at least 10 characters.
- A suppression needs an `owner`, a `reason` and a last day, `until`. The comment says when one has ended.
- `policy.yaml` and `suppressions.yaml` are read strictly. A copy of the whole `policy.yaml` must lose `gate.watch_paths`, which did nothing.
- The sweep's prompts no longer contain free text from tags, names or errors.

### Fixed

- A GitHub token stored with a line break could end up in the run's ledger, as part of an error message. Such a token is now refused.

## [0.4.0]

The figures say how sure they are, and you can check them. Evaluate and publish must be the same version. The methodology has not
yet been reviewed by a carbon accountant outside the project.

### Added

- **How sure a figure is.** Each measured change, and the total, also show what they would be with the other published values:
  a second source for the grid (Ember, outside the US), and each processor that an instance type may run on. Thresholds still
  use the figure itself, and no figure changed.
- **The methodology has a version**, in every comment, check, ledger and prediction. What is in scope and what is not is
  written down ([METHODOLOGY.md](docs/METHODOLOGY.md#0-scope)), and each comment says it in one sentence.
- **Real prices.** `emissiongate prices` makes the gate's price file from AWS's public price list or your billing export
  ([how](docs/USING_THE_GATE.md#prices)). The comment says which one it used. With your billing export, readers of the comments
  can work out your rates.
- **Was the gate right?** `emissiongate calibrate` compares its predictions with the load measured after deploy
  ([how](docs/GATE.md#7-calibration-loop--predict-on-the-pr-verify-after-deploy)).
- **Beside AWS's own figures.** `emissiongate reconcile` compares our figure for a bill with AWS's carbon export, by month, region
  and service ([what is compared](docs/METHODOLOGY.md#4-reconciliation)).

### Changed

- In the gate's JSON files, `usd_synthetic_yr_delta` is now `usd_yr_delta`, because the prices can be real.

### Fixed

- The gate stopped with an error in 25 AWS regions when a pull request added or enlarged a group that may get a schedule
  suggestion.
- The gate reads your own telemetry. It accepted only files labelled synthetic, and stopped with an error otherwise. A file that
  cannot be used now gives an assumed load and a note.

## [0.3.0]

The gate reads infrastructure code as people write it. Evaluate and publish must be the same version.

### Added

- **Several projects in one pull request.** One comment has a section for each project that changed, and a total
  ([how it finds them](docs/CONFIGURATION.md#several-projects)). Workspaces and variable files are supported.
- **A directory of plans** for `--plan-json`, `--base-plan` and `--head-plan`, with one file for each project.
- **Every EC2 instance type that Cloud Carbon Footprint has figures for**, instead of 18.
- **More resources:** groups with several instance types, EKS node groups, ECS on Fargate, Aurora, DocumentDB, Neptune,
  ElastiCache, OpenSearch, Redshift, MSK and SageMaker endpoints. A Multi-AZ database now counts its standby.
- A provider region that is a variable is read from the plan.

### Changed

- **Figures can differ from 0.2.0**, because more of a change is counted. More pull requests may need an acknowledgement.
- Suggestions work on ordinary code: a launch template in another file, comments, no `provider` argument, Windows line
  endings. One is shown only if its own plan has the effect that its figure is for.
- An increase over the threshold needs an acknowledgement also when another part of the pull request could not be evaluated.
- Changed code that no project uses makes the result "not evaluated". List the projects if that is not right.

### Fixed

- A group's launch template is found when a module names it through a local, an output or a `dynamic` block.
- A group whose launch template has a protected tag gets no suggestion. This includes tags for instances and a provider's `default_tags`.

### Known problem

- The gate stops with an error, and the check fails, when a pull request adds or enlarges an Auto Scaling group that may get a
  schedule suggestion (`Environment` is `dev`, `test` or `staging`) in a region outside this list: `us-east-1`, `us-east-2`,
  `us-west-1`, `us-west-2`, `ca-central-1`, `eu-west-1`, `eu-west-2`, `eu-west-3`, `eu-central-1`, `eu-north-1`, `ap-south-1`,
  `ap-southeast-1`, `ap-northeast-1`. 0.2.0 has the same problem. It will be fixed in the next version.

## [0.2.0]

The first release: the pull-request gate as something you can install. It is not yet for production use; see
[ENTERPRISE_READINESS.md](docs/ENTERPRISE_READINESS.md).

### Added

- **A GitHub Action** with two commands, `evaluate` and `publish`, for github.com and GitHub Enterprise
  ([how to use it](docs/USING_THE_GATE.md)). GitHub Enterprise Server is untested on a real server.
- **A container image** for amd64 and arm64 with OpenTofu and the AWS provider, signed, with provenance and an SBOM.
- **Plan-JSON mode:** the gate reads a plan your own pipeline made, with OpenTofu or Terraform ([recipes](docs/PLAN_JSON.md)).
- **Configuration** in `.emissiongate/config.yml`, and one for a whole organisation ([reference](docs/CONFIGURATION.md)).
- **`emissiongate gate --local`** and two pre-commit hooks ([how to use them](docs/LOCAL.md)).
- Annotations on the changed lines, and a check run as well as a comment.

### Changed

- The gate works without prices. Cost is then not shown, and carbon is.
- Suggestions respect protected tags, required tags and suppressions, as the sweep's pull requests already did.

### Security

- Code from a pull request is planned in a container with no network, no token and no privileges. What it leaves
  behind is treated as untrusted. The controls and their tests are in the [threat model](docs/THREAT_MODEL.md).
- Policy and configuration come from the base commit, never from the pull request.
