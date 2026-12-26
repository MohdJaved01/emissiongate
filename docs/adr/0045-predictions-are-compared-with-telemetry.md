# ADR-0045: The gate's predictions are compared with telemetry after deploy

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds the calibration that GATE §7 and milestone M10 designed. Builds on ADR-0019 (no cloud credentials)
- Changes no invariant

## Context

A new resource is estimated at 50% load. Nobody knows if that is right for a given customer. The gate already keeps each prediction,
but not which machine it was for, so nothing could compare it.

The gate also accepted telemetry only if it was labelled synthetic. A customer who followed the guide with real data got an error.

## Decision

- **`emissiongate calibrate`** reads the `prediction.json` files, the telemetry the gate already reads, and a small file that says when each
  commit was deployed. The customer's deploy job writes that. No network and no credentials.
- **Same factors on both sides**, or no comparison. Otherwise a new factor file would look like an error of the assumption.
- **What could not be compared is listed**, with the reason. A good result over few resources must not look like a good result over all.
- **A prediction ends at the next deploy of the same resource**, if the gate has a prediction for that one too. The hours after it belong to
  the next one. A change that the gate has not seen is not known.
- **Medians by basis**, not one average: one idle GPU would hide everything else.
- **Nothing is tuned by itself.** The 50% default stays until a person changes it, with an ADR.
- **The gate reads the customer's own telemetry.** Each file must say if it is synthetic. The load is assumed and a note says
  why if that is not what the workflow declares, the file does not fit, it is older than the look-back window, or the type has a GPU and
  the file has no load for it. The CPU's load used to stand in for the GPU's.

## Consequences

- The result is `calibration.json` with a ledger beside it. The evidence bundle (E6) can take it as it is.
- Getting the artefacts of merged pull requests from GitHub stays manual until `sync-feedback` is built (E11).
- Only resources in the root module of the only project have telemetry, as before.
- On the demo estate it proves the loop, not the default: its telemetry is made up.
