# ADR-0038: What a resource runs: several types, several groups, and managed services

- Status: accepted (2026-12-24, under the maintainer's standing approval for E3)
- Date: 2026-12-24
- Builds on ADR-0031 (Multi-AZ was "not quantified") and ADR-0036 (service names)
- Changes no invariant

## Context

A figure needed one instance type and one count. Much of real infrastructure is not like that: a group that may
run any of five types, a search domain with data and master nodes, a database with a standby, a Fargate task without
a machine.

## Decision

- **A resource runs groups of nodes, and each group has the types it may run** (`core/fleet.py`).
  `core/runs.py` reads them, one reader per resource type.
- **Several possible types: the mean, and a range over all of them.** Which one AWS picks depends on
  capacity and price on the day. The central value is the mean of the types, each as likely as the next
  (EG-simplification-5). The range goes from the smallest at the lowest load to the largest at the
  highest. The range of a *change* is over every pair that can stand before and after; a group that keeps its
  list keeps its type. Such a resource is always `assumed`, also where there is telemetry.
- **A Multi-AZ database runs two instances, a Multi-AZ DB cluster three.** CCF doubles the compute of Multi-AZ
  databases too. The standby gets the same load, though it does less,
  and takes no work from the database when there is a measured load.
- **Fargate is vCPU and memory at CCF's average processor.** The comment says so. CCF uses that processor too, but
  counts Fargate's memory as SSD storage, which gives it almost no energy. Here memory is memory.
- **Redshift nodes** have the vCPU and memory of CCF's table, also at the average processor, since CCF names none.
- **ECS tasks on EC2 have no figure of their own.** Their instances are in the plan as a group, and would be
  counted twice. A service that moves between Fargate and EC2 is "not quantified": it still runs, so it is no saving.
- **Schedules may have any number of weekly times and sizes.** The figure counts instance hours. An action
  without a recurrence happens once and is left out, if there are weekly ones. With several sizes a measured load
  is not used, because it does not say at which size it was measured.
- **What follows use has no figure**: Lambda, S3, the serverless kinds. A plan does not say how much they are
  used, and any number would be ours. They are listed as "not assessed" with that reason, and never make a check
  fail by themselves.
- **No figure is taken from AWS's defaults.** A node group without `instance_types` runs `t3.medium` today, but the
  plan does not say so, and it is "not quantified".

## Consequences

- The result has a new attribute, `nodes`, and two new optional fields, `kg_co2e_yr_delta_low` and `_high`.
  Evaluate and publish must be the same version, as before.
- Suggestions are still only for groups with one type.
- Storage inside a managed service (database, search and cache volumes) is not counted. It is small: about 12 kWh
  a year for each TB of SSD, before replication.
