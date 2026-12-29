# Policy cookbook

Settings for common wishes, ready to copy into `.emissiongate/config.yml`. For whoever decides how strict the check is. Every key: [reference](CONFIG_REFERENCE.md).

Each recipe has a second block with cases that show what it does. Our tests run every one of them. You can do the same with yours:

```bash
emissiongate policy test cases.yml --config .emissiongate/config.yml
```

Whole policies for one person, a team and an organisation, with more cases, are in [`examples/policies/`](../examples/policies/).

## Inform, and stop nothing

For the first weeks. The comment shows every figure, and only a change that is huge, or cannot be evaluated, makes the check red. Leave the check out of the required ones as well.

<!-- recipe: config -->
```yaml
version: 1
gate:
  warn_kg_co2e_yr: 25
  ack_kg_co2e_yr: 100000
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: a large increase is only a warning
    changes: [{environment: dev, kg_co2e_yr: 5000}]
    expect: {status: pass_with_warning, check: success}
  - name: what has no figure is still red
    changes: [{environment: dev}]
    expect: {status: not_evaluated, check: failure}
```

## Find the right threshold

Do not guess. Run the recipe above for some weeks, then look at what your pull requests came to:

```bash
emissiongate evidence export runs/* --out runs.jsonl
```

The first line of each run has `net_kg_co2e_yr`. Set `ack_kg_co2e_yr` so that about one pull request in twenty is above it: people read a question they get rarely. For a feeling of size: an `m5.large` that runs all year, half
busy, in Ireland is about 14 kgCO2e.

## Stricter in production

Resources whose `Environment` tag says production have a lower threshold than the rest, and the author of the pull request cannot accept.

<!-- recipe: config -->
```yaml
version: 1
gate:
  rules:
    - name: production
      environments: [prod, production, prd, live]
      ack_kg_co2e_yr: 50
      approval:
        separation_of_duties: true
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: the same increase asks in production
    changes: [{environment: prod, kg_co2e_yr: 60}]
    expect: {status: ack_required, check: failure}
  - name: and only warns elsewhere
    changes: [{environment: dev, kg_co2e_yr: 60}]
    expect: {status: pass_with_warning, check: success}
  - name: a missing tag counts as production
    changes: [{kg_co2e_yr: 60}]
    expect: {status: ack_required}
  - name: the author cannot accept
    author: sam
    changes: [{environment: prod, kg_co2e_yr: 60}]
    accepted: {by: sam, reason: a second node for the launch}
    expect: {status: ack_required}
  - name: somebody else can
    author: sam
    changes: [{environment: prod, kg_co2e_yr: 60}]
    accepted: {by: alex, reason: a second node for the launch}
    expect: {status: accepted, check: success}
```

## I work alone

The package has a rule named `production` that keeps authors from accepting their own increase. Alone, nobody else is there. A rule of the same name replaces it.

<!-- recipe: config -->
```yaml
version: 1
gate:
  rules:
    - name: production
      environments: [prod, production, prd, live]
      ack_kg_co2e_yr: 50
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: I can accept my own
    author: sam
    changes: [{environment: prod, kg_co2e_yr: 60}]
    accepted: {by: sam, reason: a second node for the launch}
    expect: {status: accepted, check: success}
```

## One team decides about the network

A directory with owners of its own. The publish step needs a [token that can read team members](CONFIGURATION.md#who-may-accept); without it nobody counts as a member.

<!-- recipe: config -->
```yaml
version: 1
gate:
  rules:
    - name: network
      paths: [envs/network]
      ack_kg_co2e_yr: 25
      approval:
        approvers: {teams: [network-owners]}
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: an owner accepts
    author: sam
    changes: [{environment: dev, path: envs/network, kg_co2e_yr: 30}]
    accepted: {by: alex, teams: [network-owners], reason: a second VPN gateway}
    expect: {status: accepted}
  - name: nobody else can
    author: sam
    changes: [{environment: dev, path: envs/network, kg_co2e_yr: 30}]
    accepted: {by: kim, reason: a second VPN gateway}
    expect: {status: ack_required}
  - name: other directories have the usual threshold
    changes: [{environment: dev, path: envs/app, kg_co2e_yr: 30}]
    expect: {status: pass_with_warning}
```

## A reason must name a ticket

<!-- recipe: config -->
```yaml
version: 1
gate:
  approval:
    ticket: "OPS-#"
    min_reason_chars: 20
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: with a ticket
    author: sam
    changes: [{environment: dev, kg_co2e_yr: 150}]
    accepted: {by: sam, reason: "OPS-12: a load test for two weeks"}
    expect: {status: accepted}
  - name: without one
    author: sam
    changes: [{environment: dev, kg_co2e_yr: 150}]
    accepted: {by: sam, reason: a load test for two weeks}
    expect: {status: ack_required}
```

## Do not pass what was hardly measured

By default one figure is enough, and the comment lists what has none. Here, four of five changed resources of a kind the gate can measure must have one.

<!-- recipe: config -->
```yaml
version: 1
gate:
  min_coverage: 0.8
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: half is not enough
    changes: [{environment: dev, kg_co2e_yr: 1}, {environment: dev}]
    expect: {status: not_evaluated, check: failure}
  - name: all of them are
    changes: [{environment: dev, kg_co2e_yr: 1}, {environment: dev, kg_co2e_yr: 2}]
    expect: {status: pass, check: success}
```

## No suggestions for some resources

A tag protects a resource, and a suppression turns off one suggestion until a date. Both only stop suggestions: the resource still counts in the net change.

<!-- recipe: config -->
```yaml
version: 1
protected_tags:
  - {key: Team, values: [payments], action: refuse}
suppressions:
  - resource_id: aws_autoscaling_group.batch
    intervention: schedule
    owner: data-platform
    until: 2099-12-31
    reason: runs a quarterly job that telemetry does not show
```

<!-- recipe: cases -->
```yaml
version: 1
cases:
  - name: a payments resource gets none
    tags: {Environment: dev, Owner: web, Team: payments}
    expect: {suggestions: []}
  - name: the batch group gets no schedule
    resource_id: aws_autoscaling_group.batch
    tags: {Environment: dev, Owner: data-platform}
    expect: {suggestions: [rightsize, graviton, storage_tier, time_shift]}
```

## No suggestions at all

<!-- recipe: config -->
```yaml
version: 1
gate:
  max_suggestions: 0
```

This also makes the check faster, because each suggestion is planned.

## The same rules in every repository

Put the file into a repository of your own and check it out in both workflows: [an organisation's defaults](CONFIGURATION.md#an-organisations-defaults). A repository can then only be stricter than what that file sets, and is
free in what it leaves out. So set `ack_kg_co2e_yr` there too. With such a file, break-glass for incidents and `not_evaluated_conclusion: neutral` can only be set in it.
