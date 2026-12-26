# ADR-0043: Prices come from the customer's own files

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0029 (cost is optional and decides nothing) and ADR-0019 (no cloud credentials)
- Changes no invariant

## Context

The gate could only show the demo's synthetic prices. For a real repository the cost was always "unknown". AWS publishes its
prices as files, and a customer's Cost and Usage Report has what they really pay.

## Options

| Option | Why not, or why |
|---|---|
| call AWS's Price List API in the gate | needs cloud credentials and network in the step that has neither |
| vendor AWS's prices in the package | large, soon out of date, and we would answer for them |
| the gate reads the price list or the bill itself | hundreds of MB in each run, and a billing file beside pull-request code |
| **a command makes a small file, the gate reads that** | done once a month, outside the gate, with no network of its own |

## Decision

- `emissiongate prices --price-list FILE` reads AWS's public CSV of AmazonEC2. It takes on-demand Linux with shared tenancy
  and nothing pre-installed.
- `emissiongate prices --billing PATH` reads a Cost and Usage Report 2.0. The price is AWS's effective cost divided by the hours,
  so reservations and savings plans are shared out. For EC2 it takes plain Linux only. Spot and Multi-AZ lines are not used.
- The result, `prices.json`, has prices by region and type, the source and the date. It has no account, resource or tag.
- **A price that is not certain is left out**, so the cost is unknown: another region, a currency other than USD, a type with
  two prices in the list or on the bills of two services, or a volume that also costs by its speed (io1, io2).
- **A file that cannot be used does not fail the gate.** The cost is unknown and a note says why. The synthetic prices never
  take its place.
- The comment names the source in fixed words, with the date.

## Consequences

- With `--billing`, comments show costs made with the customer's own rates, to everyone who can read the pull request.
  The command and the documents say so. The price list is the choice for a public repository.
- Databases have a price only from the bill: in AWS's list it depends on the engine. In the bill it is the mean over the engines.
- Services billed in another way, such as Fargate, have no price yet.
- The field `usd_synthetic_yr_delta` is now `usd_yr_delta`. Evaluate and publish must be the same version, as before.
- The sweep still uses the synthetic estate's prices. It works on real data from E11.
