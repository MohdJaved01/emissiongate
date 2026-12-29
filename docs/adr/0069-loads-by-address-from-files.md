# ADR-0069: The load of a resource is found by its address, and comes from files that the customer fetched

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0019 (files only, no cloud credentials), ADR-0031 (reading a customer's plan) and ADR-0067 (the sweep's inventory)
- Changes no invariant

## Context

A file with metrics had the name of a resource, `metrics/web.json`. That says which resource it is only in the top directory of the only project. So the gate assumed the load of everything in a module, and the sweep left it out.
Most real code is in modules.

Nobody could make these files either, except by writing a program. The roadmap of E11 has connectors for CloudWatch and Prometheus, and a store in which the sweep publishes loads for the gate.

## Decision

- **A file is named by the address**, percent-encoded: `metrics/module.app%5B%22eu%22%5D.aws_instance.web.json`, with `<project>~` before it if the repository has several projects. It must also say so inside (`resource_id`, `project`), because
  some file systems do not tell `Web` from `web`. The old names still work where they are certain: for one project's top directory, and a name that one resource has.
- **The sweep and the gate read the same files.** There is no second store with summaries: hourly values are small, and a summary would hide when they were measured.
- **`emissiongate metrics queries`** reads the plan and writes requests for CloudWatch's `GetMetricData`. The customer runs them with their own role. **`emissiongate metrics import`** makes the files from the answers, and from range queries of
  Prometheus whose series have the labels `address` and `series`. Neither command uses a network or a credential, so the engine still has no code that talks to a cloud.
- **What was not measured is not guessed.**
  - The number of instances of an Auto Scaling group comes from `GroupInServiceInstances`, which the customer has to switch on. Without it there is no file.
  - A single machine sends nothing while it is off, so an hour without data after the first one with data counts as off.
  - An hour without a load is unknown. A machine with a GPU has a load only if both are known, and several machines only if all that ran have one.
  - Hours in which none ran count. So a group that worked one hour in four has a quarter of the hours in a year.
  - A storage class counts only if the bucket still sends its size, at most three days late. An old size is history.
  - A Prometheus series that says that none ever ran is not used. A wrong label looks the same.
  - An answer that is not complete, or a load above 100%, stops the import, and no file is written.
- **What is in a module gets a figure and no pull request.** The sweep names the best change and its saving, and says why somebody has to make it by hand. The code of a module may be used elsewhere, also by other repositories.
  The same holds for instances that differ but share their code, and for two resources of one name.

## Consequences

- With loads for modules the gate's figures get narrower, and they can be compared after deploy (`calibrate`).
- If the instances of one `count` start to differ, they are looked up one by one, and their load is assumed until the metrics are fetched again.
- Azure Monitor and Google Cloud Monitoring wait until the engine has factors for these clouds.
- The hour a machine was started or stopped in counts as a whole one. The number of a group is its mean of the hour, not rounded: one instance for 25 minutes in each hour would otherwise be none at all.

## Alternatives

- **Ask CloudWatch ourselves.** It needs a credential in the process that reads the customer's plan, and an AWS library. ADR-0019 decided against both.
- **An index file from address to file.** One more file that can be wrong. A name needs none.
- **Draft fixes in local modules.** The fix would be right for one caller and unknown for the others. It can come later, for a module that is called once.
