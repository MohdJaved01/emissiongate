# Configuration

For teams that use the gate. A repository needs no configuration; without a file, the defaults in
[`policy.yaml`](../src/emissiongate/data/policy.yaml) apply. Why it works this way:
[ADR-0033](adr/0033-consumer-configuration.md).

## A repository's file

Commit `.emissiongate/config.yml` to the default branch. Say only what should differ:

```yaml
# yaml-language-server: $schema=https://raw.githubusercontent.com/MohdJaved01/emissiongate/main/src/emissiongate/data/config.schema.json
version: 1
gate:
  warn_kg_co2e_yr: 50
  ack_kg_co2e_yr: 250
protected_tags:
  - {key: Team, values: [payments], action: refuse}
suppressions:
  - resource_id: aws_autoscaling_group.batch
    intervention: schedule
    owner: data-platform
    until: 2027-06-30
    reason: runs a quarterly job that telemetry does not show
```

| Key | Meaning | Default |
|---|---|---|
| `version` | always `1`; the only required key | — |
| `gate.warn_kg_co2e_yr` | net change per year that adds a warning | 25 |
| `gate.ack_kg_co2e_yr` | net change per year that needs a human's acknowledgement | 100 |
| `gate.ack_label` | the label that, with a review, acknowledges | `eg/carbon-accepted` |
| `gate.not_evaluated_conclusion` | `failure` or `neutral`. GitHub counts `neutral` as passing | `failure` |
| `gate.min_coverage` | share of the changed resources of a kind the gate can measure that must have a figure, 0 to 1. Below it: not evaluated. Types it cannot read are listed as "not assessed" and not counted | 0 |
| `gate.approval` | what every acceptance must meet, see [below](#who-may-accept) | a reason of 10 characters |
| `gate.rules` | stricter for some environments or directories, see [below](#rules-for-a-part) | production: not the author |
| `gate.break_glass` | who may let an increase through in an incident, see [below](#break-glass) | nobody |
| `gate.assumed_utilisation_band` | lowest and highest load assumed without telemetry | `[0.10, 0.90]` |
| `gate.assumed_gpu_utilisation` | GPU load assumed without telemetry | 0.50 |
| `gate.max_suggestions` | suggestions in one comment, 0 to 20 | 3 |
| `gate.assumed_schedule` | weekly on and off time (cron) of a suggested schedule | weekdays 08:00 to 20:00 |
| `schedule_allowed_environments` | `Environment` tags where a schedule may be suggested; replaces the list | dev, test, staging |
| `required_tags` | a resource without one is protected; **added** to the defaults | Environment, Owner |
| `protected_tags` | resources that are never touched (`refuse`) or only partly (`restrict`); **added** | [`policy.yaml`](../src/emissiongate/data/policy.yaml) |
| `projects` | the directories that are planned on their own, see [below](#several-projects); at most 200. Not in an organisation's file | found by the gate |
| `suppressions` | suggestions you do not want, until a date. Each needs an `owner`, a `reason` and `until`, its last day. `resource_id` is the address in the code, `intervention` is `*` or one of `rightsize`, `schedule`, `graviton`, `storage_tier`, `time_shift`; **added** | none |

Tags and suppressions limit what the gate **suggests**, never what it measures: a protected resource
still counts in the net change. With `count` or `for_each`, one protected instance protects the block
they share, and a tag whose value the plan does not know yet counts as protected. Because `Environment` and `Owner` are required by default, a resource
without them gets no suggestion, and the comment says so.

A pull request that edits the file is checked with the file as it was before. The new values apply once
it is merged.

**Check it before you commit.** This prints the gate settings it leads to, or every problem and exit
code 2:

```bash
emissiongate config validate .emissiongate/config.yml
```

`emissiongate config schema` prints the JSON Schema. The schema helps an editor; `config validate` also
checks what a schema cannot, for example that the warning threshold is not above the other one.

**A file that cannot be used fails the check**, with the reason. That covers an unknown or repeated key, a
wrong type, a key without a value, a number that is not plain decimal, a YAML alias, and a `config.yml` that
is a symlink. The gate never goes on with a default in place of
something you wrote.

Outside the Action, `emissiongate gate` reads the file only with `--config-from-base`, and says so when it
does not.

## Who may accept

An acceptance is always the label and a review with a reason, on the last commit, by one person with write access
([GATE.md](GATE.md#1-how-it-behaves--one-pull-request-start-to-finish)). `approval` asks for more, under `gate` for every acceptance or in a rule for a part:

```yaml
gate:
  approval:
    min_reason_chars: 20
    ticket: "OPS-#" # `#` is a number: the reason must have OPS-12, for example
    separation_of_duties: true # whoever accepts did not open the pull request
    approvers:
      teams: [platform-leads] # short names, in the repository's organisation
      users: [alex]
```

**Teams need a token.** `github.token` cannot read who is in a team. Give the publish step `members-token`, an installation token of a GitHub App
with *Members: read* and nothing else. Without it nobody counts as a member, and the comment says that the acceptance does not count.
On GitLab a team is a group directly below the project's top group ([more](PIPELINES.md#4-accept-an-increase)). On Azure DevOps and Bitbucket, teams do not count, and `users` has the IDs of accounts. Without them nobody can accept there ([more](PIPELINES.md#azure-devops)).

## Rules for a part

A rule covers resources by the value of their `Environment` tag, by the directory of their project, or by both. It can have lower thresholds, ask more of whoever
accepts, or both:

```yaml
gate:
  rules:
    - name: production
      environments: [prod, production, prd, live]
      ack_kg_co2e_yr: 50
      approval: {separation_of_duties: true}
    - name: network
      paths: [envs/network] # with every directory below it; `.` is all of them
      approval: {approvers: {teams: [network-owners]}}
```

- The net change of what a rule covers is compared with the rule's threshold, besides that of the whole pull request. All rules apply; none takes
  back what another asks.
- **A resource whose `Environment` tag is missing or not readable is covered by every rule for an environment.** The same goes for a plan made elsewhere that does
  not say its directory.
- **The package has the rule `production`: the author cannot accept their own increase there.** If you work alone, replace it with a rule of the same name
  ([example](../examples/policies/one-person/config.yml)).

## Break-glass

```yaml
gate:
  break_glass:
    label: eg/break-glass # the default
    teams: [on-call]
```

In an incident, one of these people adds the label and submits a review with a reason. They may be the author, and the other rules for an acceptance do not
apply. The comment, the check and the ledger say that it was break-glass. It covers an increase, not a change that could not be evaluated.

## Test a policy

```bash
emissiongate policy test tests.yml --config .emissiongate/config.yml --org-config org/
```

```yaml
version: 1
cases:
  - name: the author cannot accept in production
    author: sam
    changes: [{environment: prod, path: envs/app, kg_co2e_yr: 150}]
    accepted: {by: sam, teams: [], reason: a second node for the launch}
    expect: {status: ack_required, check: failure}
  - name: a payments resource gets no suggestion
    tags: {Environment: dev, Owner: web, Team: payments}
    expect: {suggestions: []}
```

A change without `kg_co2e_yr` has no figure, and one without `environment` has no readable tag. Exit code 1 means that a case came out otherwise, and 2 that a file
cannot be read. [`examples/policies/`](../examples/policies/) has a policy for one person, for a team and for an organisation, with their cases.

## Several projects

If a repository has several root modules, the gate finds them: the top directory, and every directory with a
`provider`, `backend` or `cloud` block that no other directory calls as a module. List them when that is not right, or when
a project needs a workspace or variable files:

```yaml
version: 1
projects:
  - dir: network
  - dir: app
    workspace: prod
    var_files: [env/prod.tfvars]
  - dir: app
    workspace: test
    var_files: [env/test.tfvars]
```

| Key | Meaning |
|---|---|
| `dir` | the directory, from the top of the repository; `.` is the top |
| `name` | what the comment calls it. Default: the directory, and the workspace in brackets: `app (prod)` |
| `workspace` | the workspace to plan with, for code that uses `terraform.workspace` |
| `var_files` | variable files (`.tfvars`, `.tfvars.json`), in order, as paths from `dir` |

The comment names changed code that is in none of the listed projects. A pull request is checked with the list as it was
before, plus any new directory it adds that is a project by the rule above.
The comment has a section per changed project, and the thresholds apply to the total. Details: [GATE.md](GATE.md), section 3c.

## An organisation's defaults

Keep a `config.yml` with the same format in a repository of your own, and check it out in **both**
workflows, pinned like any other dependency:

```yaml
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          repository: your-org/emissiongate-config # its config.yml is at the top
          ref: 0000000000000000000000000000000000000000 # a full commit SHA
          path: org
          persist-credentials: false
          # a private repository also needs `token`, read-only, from a GitHub App
      - uses: MohdJaved01/emissiongate@9bc45d21cadd1bbce5cedfbdc82ee0455bc5dc02 # v0.10.0
        with:
          org-config: org
          # the other inputs stay as they are
```

The order is: the package's defaults, then the organisation's file, then the repository's. **A repository can only make
stricter what its organisation's file sets**; a file that loosens it is refused, and the message says which key. What the organisation leaves
out, a repository may choose, so set `gate.ack_kg_co2e_yr` there. To leave room, add limits to the organisation's file:

```yaml
limits:
  ack_kg_co2e_yr: 500 # the highest a repository may set
```

Break-glass and `neutral` for a change that was not evaluated can only come from the organisation. A repository's rules must have names of their
own. `emissiongate policy validate org/config.yml` checks the file.

Put both files under CODEOWNERS, for example `/.emissiongate/ @your-org/platform-leads`, and require a review by code owners in branch
protection: whoever can change the policy can change what it asks. In the workflow on `pull_request`, avoid a secret for
a private configuration repository: a pull request can change that workflow. A public or internal
repository needs none.

## Updates

A later version reads the files of the minor version before. If a key gets a new name, the old one goes on working for at least one minor version, and the comment and `emissiongate config validate` say what to
change ([OPERATIONS.md](OPERATIONS.md#updates)).

## Replacing every default

`.emissiongate/policy.yaml` and `suppressions.yaml`, the older way, still replace the whole default file. They
must have every guardrail (`emissiongate policy validate policy.yaml` checks that), and they do not follow later changes of the defaults. They cannot be used together
with a `config.yml` or an organisation's file: the gate refuses the mixture.
