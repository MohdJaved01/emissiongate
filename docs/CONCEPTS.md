# Concepts

What the words in the comment mean, for whoever reads a pull request with one. The formulas are in the [methodology](METHODOLOGY.md).

## What is compared

The gate looks at the infrastructure **before** and **after** the change: two plans, one of the default branch and one of what merging the pull request gives. So it does not matter how old the branch is. (Up to version 0.7.0 it did: what others had merged since
could count as undone. Bring the branch up to date first.) On your machine the first plan is of the point where your branch began. Or one plan of your own,
which already has both. It reads what a resource is (type, number, region, hours on), not what it does.

**Net change** is everything after minus everything before, for one year of running. A pull request that moves servers to a better region and adds others gets one number for both.

## Where a figure comes from

1. **Electricity.** The power of the processor, GPU, memory and disk at the load they have, plus the data centre's overhead. The coefficients are those of
   [Cloud Carbon Footprint](https://www.cloudcarbonfootprint.org/), an open project.
2. **Emissions.** Electricity times the yearly average of the grid where the region is. This is called *location-based*. Certificates or contracts for green electricity are not in it.

Making the hardware, network traffic, and storage inside managed services are **not** counted, and the comment says so.

No language model takes part. The same input gives the same figure, to the last digit.

## How sure it is

| Word | Meaning |
|---|---|
| **observed** | the load was measured, and you gave it to the gate |
| **projected** | an observed load, spread over the new size: the work stays the same |
| **assumed** | nobody knows the load. The figure is for half load, and the range beside it is for 10% to 90% |

An assumed figure never comes without its range. There is a second range, from the published values that differ between sources. Even an observed figure is an **estimate** and not a meter reading.
[What you may say with it](compliance/CARBON_CLAIMS.md).

## Coverage

| Word | Meaning |
|---|---|
| **quantified** | it has a figure |
| **not quantified** | of a kind the gate can measure, but something is missing, such as its region. The comment says what |
| **not assessed** | of a kind it cannot measure, such as a bucket or a function, or a change that moves no figure |

"Pass" speaks only of what was quantified, so look at this line first. `gate.min_coverage` makes it a condition.

## The check

| Result | Check | Meaning |
|---|---|---|
| pass | green | below the thresholds |
| pass, with a warning | green | someone should read it |
| acknowledgement required | red | a person has to decide |
| accepted | green | a person has decided, and the comment says who and why |
| not evaluated | red | the gate cannot tell. An organisation can choose *neutral*, which GitHub counts as passing |
| refused | red | the gate does not trust what it was given |

**Acknowledgement** is a label and a review with a reason, for exactly one commit. A new push needs a new one. The gate records it and does not judge it.

**A rule** makes a part stricter, for example production, or one directory. [Break-glass](CONFIGURATION.md#break-glass) lets named people through in an incident.

## Suggestions

A lower-carbon way to write the same resource: a smaller size, an ARM type, hours off at night. They come from fixed templates, and only those are shown whose plan worked and had the promised effect.
The gate never commits one. Whether the software runs on ARM, or the night is really free, only you know.

A resource that your policy [protects](CONFIGURATION.md) gets none, and one without an owner or environment tag gets none either.

## Evidence

Each run leaves a directory with the result, everything it was made from, and a ledger of every step. Anyone can check that its parts still fit together, and make the result again. Who wrote it, only a [signature](EVIDENCE.md) shows. [How](EVIDENCE.md).

## Two parts, for safety

A pull request can contain anything, so the part that reads its code has no token, and no network when it plans. If your own pipeline makes the plan, [that job has to be safe on its own](PLAN_JSON.md#your-plan-job-must-be-safe-on-its-own). The part that writes the comment has a token and never sees the code. That is why there are two workflows.
[Threat model](THREAT_MODEL.md).

## The sweep

The same engine can also look for waste in infrastructure that already runs, and draft the fix. It is a first version that opens no pull requests yet, and these pages are about the gate. [What is planned](ENTERPRISE_READINESS.md).
