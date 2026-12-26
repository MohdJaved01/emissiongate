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
| `gate.assumed_utilisation_band` | lowest and highest load assumed without telemetry | `[0.10, 0.90]` |
| `gate.assumed_gpu_utilisation` | GPU load assumed without telemetry | 0.50 |
| `gate.max_suggestions` | suggestions in one comment, 0 to 20 | 3 |
| `gate.assumed_schedule` | weekly on and off time (cron) of a suggested schedule | weekdays 08:00 to 20:00 |
| `schedule_allowed_environments` | `Environment` tags where a schedule may be suggested; replaces the list | dev, test, staging |
| `required_tags` | a resource without one is protected; **added** to the defaults | Environment, Owner |
| `protected_tags` | resources that are never touched (`refuse`) or only partly (`restrict`); **added** | [`policy.yaml`](../src/emissiongate/data/policy.yaml) |
| `projects` | the directories that are planned on their own, see [below](#several-projects); at most 200. Not in an organisation's file | found by the gate |
| `suppressions` | suggestions you do not want, until a date or for good. `resource_id` is the address in the code, `intervention` is `*` or one of `rightsize`, `schedule`, `graviton`, `storage_tier`, `time_shift`; **added** | none |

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
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          repository: your-org/emissiongate-config # its config.yml is at the top
          ref: 0000000000000000000000000000000000000000 # a full commit SHA
          path: org
          persist-credentials: false
          # a private repository also needs `token`, read-only, from a GitHub App
      - uses: MohdJaved01/emissiongate@8594cf0300500b970ef00644a1e5d779188e9557 # v0.3.0
        with:
          org-config: org
          # the other inputs stay as they are
```

The order is: the package's defaults, then the organisation's file, then the repository's. **A repository
can still raise a threshold its organisation set.** Limits that a repository cannot pass are planned (E5);
until then, protect `.emissiongate/` with CODEOWNERS. In the workflow on `pull_request`, avoid a secret for
a private configuration repository: a pull request can change that workflow. A public or internal
repository needs none.

## Replacing every default

`.emissiongate/policy.yaml` and `suppressions.yaml`, the older way, still replace the whole default file. They
have no strict schema, and they do not follow later changes of the defaults. They cannot be used together
with a `config.yml` or an organisation's file: the gate refuses the mixture.
