# ADR-0044: Where grid factors come from, and who notices a change

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0007 (tiers), ADR-0036 (extraction) and ADR-0042 (a second published value)
- Changes no invariant. One option below would change invariant 5, so it is left to the maintainer

## Context

The factors are from Cloud Carbon Footprint at one commit. On 26 Dec 2026 that is still its newest one. Some of its grid values are
old or, for Zurich, probably wrong ([METHODOLOGY.md §3c](../METHODOLOGY.md)). Nobody would notice if it published better ones.

## Which source

| Source | Licence and form | Decision |
|---|---|---|
| Cloud Carbon Footprint | Apache-2.0, a value for each AWS region, parts of the US | stays the factor |
| Ember, yearly data | CC BY 4.0, a value for each country, life cycle, 2025 | the second value beside each figure (ADR-0042) |
| EPA eGRID | public domain, parts of the US | wanted as the second value for the US; its site refused our connection, so still to do |
| AWS's own reports | totals of a customer's account, not a grid value | for reconciliation only |
| a customer's Electricity Maps or WattTime licence | the customer's | **not built.** Invariant 5 says that factors come only from the vendored files or a documented live API. A value typed into a config file is neither. The maintainer would have to change the invariant first |

Whether Ember should replace CCF is a question for the methodology review. It would move every figure.

## Who notices

- `.github/workflows/factors.yml` runs once a month. It downloads both sources and compares them with ours
  (`scripts/check_sources.py`): any change in the five CCF files, and in Ember's a new year or a change of 1% or more.
- It opens **one issue**, and keeps that one up to date. The plan asked for a pull request. Which figures to take over is a
  decision, and a new version needs an ADR, a golden re-run and a review, so a pull request made by a job would always be incomplete.
  It would also need a token that can write code.
- The job that reads the downloads can write nothing. The issue repeats none of their text.

## Consequences

- A new version is still made by a person, as `src/emissiongate/data/factors/README.md` says.
- GitHub stops scheduled workflows in a public repository after 60 days without activity, and says so by email.
