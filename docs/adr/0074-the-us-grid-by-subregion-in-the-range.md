# ADR-0074: In the US, the range also covers EPA's value for the smaller part of the grid

- Status: accepted (2026-12-30, by the maintainer)
- Date: 2026-12-30
- Builds on ADR-0042 (a range from the other published values) and ADR-0044 (where grid factors come from)
- Changes no invariant and no figure. Ranges in four US regions change, so the methodology is version 1.3

## Context

The range of a figure covers the published values for the grid. Outside the US, Ember has a second one. In the US there was none, because
Ember has one value for the whole country. So the comment said that there is nothing to compare with.

ADR-0044 wanted EPA's eGRID as the second value. While building it we found that it is not a second source:
[Cloud Carbon Footprint says](https://github.com/cloud-carbon-footprint/cloud-carbon-footprint/blob/f584c549ee358d5980d36513267d007ecd3ee716/microsite/docs/HowItWorks/Methodology.md)
that its own US values are those of eGRID2023, for the large *NERC regions*. EPA publishes the same data for 27 smaller *subregions* too. Cloud Carbon
Footprint chose the large ones on purpose: it "feels" that they better represent the energy that data centres consume, and not what is
generated nearby. Which area is right is an open question for anybody who counts emissions by location, and the answer moves a figure by up to 35%.

| Region | NERC region, our figure, g/kWh | Subregion | Subregion / NERC |
|---|---:|---:|---:|
| `us-east-1` | 365.13 (SERC) | 270.49 (SRVC) | 0.74 |
| `us-east-2` | 376.13 (RFC) | 415.52 (RFCW) | 1.10 |
| `us-west-1` | 298.65 (WECC) | 195.04 (CAMX) | 0.65 |
| `us-west-2` | 298.65 (WECC) | 288.15 (NWPP) | 0.96 |

## Decision

- **The range covers EPA's value for the subregion too.** It is a published value for the place, and "nothing to compare with" was not true.
- **The comment says what it is:** "EPA eGRID 2023 by subregion". The methodology says that it is the same source for another area, so the range shows the choice of area. It does
  not show whether EPA's data are right: nothing here does.
- **It is used as Ember's is:** never in place of the figure, and it decides nothing.
- **Both sides of a change have the same kind of value.** A move between two US regions uses both subregions. A move between the US and another country has only
  Cloud Carbon Footprint's, as before: Ember counts the life cycle, EPA what power stations emit.
- **The values** are the CO2e total output emission rates of eGRID2023, revision 2 (12 June 2025), the newest edition. EPA's site refuses connections from the machine this is
  built on, but EPA publishes them in the [repository of its Power Profiler](https://github.com/USEPA/power-profiler) too. `scripts/extract_egrid.py` makes
  `egrid_grid.json` from that file, pinned by commit and SHA-256. The four values are, to the last digit, those of [EPA's own table](https://www.epa.gov/egrid/summary-data), as
  read on 30 Dec 2026.
- **The subregion** follows from the state that AWS names for the region, and from EPA's table of zip codes, by the main utility of each:

  | Region | AWS says | Subregion | How clear |
  |---|---|---|---|
  | `us-east-1` | N. Virginia | SRVC | all 197 zip codes that begin with 201 or 220 to 223; 65% of the state's |
  | `us-east-2` | Ohio | RFCW | all zip codes of the state |
  | `us-west-1` | N. California | CAMX | 97% of the state's zip codes |
  | `us-west-2` | Oregon | NWPP | all zip codes of the state |

- **GovCloud has none.** AWS does not say in which state these regions are, and we do not guess.
- **Older runs are replayed by their own rules.** For a run by methodology 1.1 or 1.2 the engine leaves these values out. Then the hash of the factors is
  the one that the run recorded, and the result is the same to the last digit.
- **The monthly check** of the sources (ADR-0044) reads EPA's file too.

## Consequences

- Most comments about US regions now have a range that is wider than before. In N. Virginia and N. California our figure is at its upper end.
- A move from N. California to Oregon has a change of exactly 0, because both are in one NERC region. The range now shows that by subregion it is an increase.
- Which area to use for the figure is a question for the review. Subregions would move figures and golden values.
- `EG_FACTORS_DIR` must have three files.
- EPA's page says that there is no information about further editions, so 2023 may stay the last year, for Cloud Carbon Footprint's values as well.
- If the evaluate job is older than the publish job, the ranges are those of the evaluation.

## Alternatives

- **Leave it out, because it is no second source.** Then a comment about N. Virginia says that there is no other published value, while EPA has one that is 26% lower.
- **Ember's value for the whole US.** It is of a larger area still, and nobody would choose it for one state.
- **A copy of EPA's tables from a web archive.** It is one step further from the source than EPA's own repository.
