# ADR-0029: A missing price does not withhold the carbon figure

- Status: accepted (2026-12-23, by the maintainer)
- Date: 2026-12-23
- Changes no invariant. Invariant 5 (never invent a price) and its intent, that a missing price never
  reads as zero, are kept.

## Context

The gate computed energy, carbon and cost for a resource together. When a price was missing it raised,
so that a missing price could never pass as zero cost, and the whole resource became "not quantified".
Prices exist only as the demo's synthetic table. Any other repository therefore had every resource "not
quantified" and every pull request "not evaluated", which fails the check (ADR-0022). The gate exists
to report carbon, and cost has no part in its decision.

## Decision

In the gate, cost is optional:

- **A missing price gives an unknown cost,** `usd_synthetic_yr_delta: null`, and leaves energy, carbon and
  the verdict exactly as they would be with a price. It is never zero.
- **The comment always says so:** "cost unknown (no price for these resources)", or, when some prices are known, the partial
  sum with "unknown for N of M resources". A partial sum is never shown as the whole.
- **The ledger records** how many resources had an unknown cost.
- **The data origin is declared, not assumed.** The comment used to say "Synthetic estate" for everyone,
  which was harmless while other repositories never got a result. `EG_DATA_ORIGIN` (`synthetic` or
  `customer`), set by the workflow, now goes in the comment, the check, the ledger and the result
  (invariant 12). Without it they say "not declared". Publish uses its own setting, not the artefact's.
- **Missing factors are unchanged.** Without an energy coefficient or a grid intensity there is no carbon
  figure, and the resource is still "not quantified".

The sweep still requires its price table: it ranks by carbon and shows the cost order beside it, and its
data is synthetic until E11.

## Consequences

- No figure that was already published for a resource changes, and no golden value does. With the demo's
  prices the comment is the same as before, apart from the data origin line.
- A resource left out only for lack of a price now counts towards the net, the range and the verdict, and
  can get suggestions. A pull request can therefore move from "not evaluated" to a real result, or from a
  pass to "acknowledgement required". That is the point of the change.
- A resource that is not quantified for another reason now has a null cost too, where it used to have 0.
- `Projection.usd_synthetic_yr_delta` can now be null in `evaluation.json` and `prediction.json`. The
  evaluate and publish jobs must run the same engine version, as they do.
- Real prices, with their source labelled, remain an E4 item.
