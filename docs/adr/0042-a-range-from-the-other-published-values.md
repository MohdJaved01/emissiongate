# ADR-0042: Each figure has a range from the other published values

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0007 (one annual tier for all totals) and ADR-0036 (the processors CCF does not rate)
- Changes no invariant. Invariant 5 forbids making up a percentage of error, so none is used

## Context

An assumed load had a range. A measured figure was one number, which reads as exact. Cloud Carbon Footprint publishes no error for
its coefficients. We compared its grid intensities with Ember's for 2025. They agree within a quarter in most regions. They
do not for Zurich (368 and 39, CCF has Germany's value), Stockholm (8 and 36), Bahrain (505 and 902), Mumbai (952 and 666) and
others ([METHODOLOGY.md §3c](../METHODOLOGY.md)).

## Options

| Option | Why not, or why |
|---|---|
| a percentage, such as ±20% | no source for it: made up |
| from idle to full load | always true and says nothing; ignores what was measured |
| replace CCF's grid factors with Ember's | another method (life cycle), the whole of the US and Canada as one grid, and every golden value moves. A question for the methodology review |
| **the figure stays, and its range covers the other published values** | uses only published numbers, and shows where sources disagree |

## Decision

- **The range goes over the processors that a type may run on**, and for one that CCF does not rate, over all it does rate.
- **It goes over the two sources for the grid**, always the same one on both sides of a change. US regions have no second value: CCF
  has parts of the country, Ember has all of it.
- **It is separate from the range of an assumed load.** Mixing them would hide which one is wide, and would move golden values.
- **It decides nothing.** Thresholds use the figure. The comment says so where the difference is visible.
- **The comment always says that the coefficients have no published error**, and for how many changes there is no other value.
- `scripts/extract_grid.py` makes `ember_grid.json` from Ember's file (CC BY 4.0, credited in the comment, `NOTICE` and `THIRD_PARTY.md`).

## Consequences

- No figure and no golden value changed. G16 to G18 are new.
- A range of no width means that nothing is known, not that a figure is exact. That is easy to misread, so it is said in words.
- Known mistakes of CCF, such as Zurich, are visible but not corrected. Correcting them is for the review, with a new version.
- `EG_FACTORS_DIR` must now have both files.
- EPA's eGRID would give US regions a second value. Its site could not be reached from the machine this was written on.
