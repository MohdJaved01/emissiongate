# ADR-0046: Our figure for a bill beside AWS's own report

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0019 (no cloud credentials) and ADR-0041 (scope)
- Changes no invariant

## Context

An organisation that quotes our figures will be asked why AWS's are different. AWS replaced its Customer Carbon Footprint Tool in
June 2026. Its carbon data export still has monthly figures by account, region and service. The sweep's reconciliation only
reads the demo's made-up totals.

## Options

| Option | Why not, or why |
|---|---|
| scale our figures until they match | hides the difference, and every gate figure would then depend on one customer's month |
| compare the total of everything | includes Scope 1, Scope 3 and services we do not estimate: it could never match, and would say nothing |
| **compare location-based Scope 2 of EC2 and RDS, by month and region** | the part that is the same thing on both sides |

## Decision

- `emissiongate reconcile` reads the two exports as files, writes `reconciliation.json` and a ledger, and prints a table.
- Our side assumes the load, with the published range, because a bill does not have it. The result says if AWS's figure is inside.
- Accounts in only one file are left out and counted. The output has no account number.
- Usage without a coefficient or a grid intensity, and figures that only AWS has, are listed. A Multi-AZ cluster is one of these: the bill
  does not say how many instances it has.
- A month with figures from two versions of AWS's model is refused: they cannot be added.
- Azure and Google Cloud come with their factors (E12).

## Consequences

- It is a check of size, not of a single pull request. AWS's figures come months later and are for all resources of a service.
- It has been tested with made-up exports in the documented form, not with a real customer's. The first pilot (E10) should do that.
