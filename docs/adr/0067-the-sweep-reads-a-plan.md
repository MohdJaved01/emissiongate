# ADR-0067: The sweep reads a plan, the metrics and the prices, and no bill for each resource

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0019 (files only, no cloud credentials), ADR-0031 (reading a customer's plan), ADR-0043 (prices) and ADR-0044 (data origin)
- Changes no invariant. It ends the sweep's limit to synthetic data

## Context

The sweep only works on the demo. It joins billing rows to Terraform by the resource's name, takes the end of the telemetry from a constant, and refuses everything that is not labelled synthetic. E11 planned to read the Cost and Usage Report
or a FOCUS export for each resource, and to map cloud ids to code from the Terraform state or from tags.

Three facts speak against that:

- **AWS bills the instances of an Auto Scaling group, and the code has only the group.** The state of the group does not list its instances. AWS's documentation of the report says nothing about a tag that names the group. Instances come and go,
  so a list of today does not fit the bill of last month.
- **A figure does not need the bill.** It needs a type, a region, hours and a load. AWS's description of its FOCUS export names no column for the instance type.
- **The gate already reads what is needed.** From a plan made against real state it takes the resources as they run, with groups, launch templates, modules, regions and tags, and from the plan's configuration the file and line of each.

## Decision

- **The inventory is a plan of the default branch, made against real state** (`run --plan-json`): the same file that a plan job makes for the gate. Its *before* side is what runs. The gate's reader reads it, so both modes agree on what a resource is.
- **Hours and load come from `metrics/<name>.json`**, as in the gate: how many instances ran in each hour, and their load. A resource without them has no figure in the sweep. The sweep never assumes a load.
- **Prices come from `prices.json`**, as in the gate: from AWS's list, or from the bill as a mean for each type and region. A saving whose price is not known is "unknown". Cost still decides nothing.
- **What only the bill or the store knows** is in the metrics file, if the customer writes it there: how much a bucket stores in each class, and for how many days a volume has not been attached. Without it there is no suggestion.
- **The demo takes the same way.** The generator's code is planned offline, as the gate does it. There is one path, and the seed-42 score tests it.
- **The window ends where the data ends.** Data that is older than the look-back period is refused, unless it is synthetic.
- **Every run says whose data it is**, in its ledger, its manifest, its report and each draft (`EG_DATA_ORIGIN`, which a run with a plan must set). Metrics that say otherwise are refused. The constant `synthetic` in the contract goes.
- **A resource that is not certain is listed, and gets no pull request**: its address or its code is not clear, two resources share a name in the metrics, or the plan has a change to it that was not applied, so its code is not what runs. For now this includes everything in a module, because the metrics have only a name.

## Consequences

- The sweep's inventory has only what is in the code of the project that was planned. What runs without code is not seen. It could not get a pull request either.
- The plan has secrets in plain text. The rules of [PLAN_JSON.md](../PLAN_JSON.md) hold here too, and nothing from inside it gets into the ledger except what a figure needs.
- `tools/cur.py` and the demo's billing file go. `emissiongate prices --billing` still reads the Cost and Usage Report.
- A fix is only drafted if the code can be planned offline with the providers of the mirror. Otherwise the report has the figures and says why there is no fix.
- FOCUS is not needed for a figure. It could later give prices, as the report does now.

## Alternatives

- **Match the bill by the group's tag.** It may work if the customer activates that tag, but we found no documentation of its name in the report, and a wrong match gives a wrong figure for a resource.
- **Read the state** (`tofu show -json` without a plan). It has the same values, but no configuration, so it does not say where a resource is written.
- **Yor-style tags for the way to the code.** They say it well, but only for repositories that use them. The plan's configuration says it for all.
