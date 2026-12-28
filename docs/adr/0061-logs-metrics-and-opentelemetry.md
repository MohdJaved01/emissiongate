# ADR-0061: Logs without names, metrics from the evidence, OpenTelemetry as a file

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E9 in advance)
- Date: 2026-12-28
- Builds on ADR-0009 (no server, no dashboard), ADR-0052 (evidence) and ADR-0054 (names in it)
- Changes no invariant

## Context

Whoever runs the check for an organisation wants to know how often it fails, why and how long it takes. The ledger has all that, but also names, reasons and error texts. Logs go to places with other readers and
other retention than the evidence. The evaluate step has no network, and nothing may phone home (invariants 10 and 12).

## Decision

- **`EG_LOG=json`** writes each ledger event to standard error as one line of JSON, while the run goes on.
- **By a list of fields that may be shown**, not a list of fields to hide: numbers, yes or no, and some words of our own. A new field stays out until somebody adds it.
- **Everything on standard error goes through a filter** for tokens, keys, passwords in addresses and the values of environment variables with a secret's name. It is a second net, not the first: such things
  should not get there.
- **Metrics are made from the evidence**, by `evidence export`. There is nothing to run or to ask.
- **OpenTelemetry as a file:** `evidence export --format otlp` writes a span for each run and each step that took time, in OpenTelemetry's JSON file format, with the same fields as the logs. A collector can
  read it. We add no dependency, no endpoint and no setting for one.

## Consequences

- There are no live metrics. A run takes less than a minute, so its end is soon enough.
- To find the resource behind a line in the log, look into the ledger with the run's id and the event's number.
- The filter knows the forms of credentials that it knows. Another one could pass, if something printed it.
- OpenTelemetry's file format is marked as in development, so it may change.

## Alternatives

- **The OpenTelemetry SDK with an exporter.** Four more packages in the process that holds the token, and an address to send to, from a job whose network is closed on purpose.
- **Hide known names in the logs.** It fails silently with the first field that nobody thought of.
