# ADR-0036: Every instance type CCF knows, and a separate rule for what may be proposed

- Status: accepted (2026-12-24, under the maintainer's standing approval for E3)
- Date: 2026-12-24
- Builds on ADR-0021 (coverage target), ADR-0026 (data in the package); brings one item of E4 forward
- Changes no invariant

## Context

The factors file had 18 instance types, enough for the synthetic estate. On anyone else's code most
resources were "not quantified", so the coverage target (90%) could not be met by reading more HCL. The
script that made the file was not in the repository.

## Decision

- **`scripts/extract_factors.py` makes the file** from the same Cloud Carbon Footprint commit as before. It
  reads the TypeScript as text, stops at anything it does not know, and refuses files whose checksums are not that commit's.
  The result has 1,172 EC2 types and 304 RDS classes. Every value of the first file is the same
  (`test_factors.py` compares them), so the golden values G1–G7 did not move.
- **A managed service's node is the EC2 type in its name**: RDS, ElastiCache, OpenSearch, SageMaker and MSK.
  CCF does the same, except that it uses average watts for SageMaker and MSK Express.
- **A processor that CCF does not rate gets CCF's average.** That is CCF's own rule, and `m6i` needs it. The
  comment says so.
- **An accelerator that CCF does not rate means no figure.** CCF would count only the CPU of an `inf2` or
  `trn1`. That number would look like the whole machine, so we refuse it. We also
  refuse Apple types: CCF's watts for them look like a whole machine's, not one vCPU's.
- **A burstable type nobody has measured is assumed at its baseline** (20% for `t3.medium`), not at 50%,
  which it cannot keep up. The baselines are CCF's. A resource that exists has one load on both sides of a
  change, its present type's: two loads would publish a saving that is only a change of assumption.
- **What may be proposed is decided in `core/targets.py`, not by what is in the file.** Graviton
  suggestions go to one family per class (`m7g`, `c7g`, `r7g`, `t4g`), only from general-purpose x86 families, and only
  to the same vCPU and memory. Rightsizing stays in the family, goes down to a quarter of the vCPUs at
  most, because memory use is not measured. It is offered only in general, compute and memory families
  without local disks, and never for burstable types or bare metal. The sweep proposes only types that have a price.

## Consequences

- The first file moves to `tests/fixtures/factors/`, as the reference for that comparison.
- CCF gives some new processors surprising values: 5th-generation EPYC (`m8a`, `c8a`, `r8a`) has several times the
  watts per vCPU of the 4th. They are published as CCF has them. Judging them belongs to the
  methodology review in E4.
- Still open in E4: a scheduled job that notices a new CCF version.
