# ADR-0053: A result can be made again from what the run recorded

- Status: accepted (2026-12-26, by the maintainer, in advance for E6)
- Date: 2026-12-26
- Builds on ADR-0031, ADR-0043, ADR-0047 and ADR-0052
- Changes no invariant. No formula or figure changed

## Context

Evidence that cannot be recomputed has to be believed. The obvious way, keeping the plan and running the gate again, is not possible: a plan holds secrets, and
ADR-0031 says that it never leaves the runner.

## Decision

- **A run records facts, not the plan.** `inputs.json` has what the figures are made from: for each measured change the machine types, counts, hours, region and load
  before and after, its `Environment` tag, the policy in force, and only those prices that were used. It has no other attribute of the plan.
- **`emissiongate gate --replay DIR` makes the result again** from these facts and compares every figure, the status, the acceptance and the comment. It must be exactly
  the same: there is no tolerance. Exit 0: reproduced. 1: it differs, or a file was changed. 2: it cannot be read.
- **Each acceptance is judged again by the policy.** The ledger has what the rules were asked with: who, the reason, whether they are the author, and which of the teams they are in.
- **The gate computes its own figures through the same function** (`core/figures.py`), and judges acceptances in the same one (`core/approval.py`), so a replay does not check a second
  implementation.
- **Only the same factors and rules can replay.** If the methodology or the factors differ, it refuses and names the image to use. It never gives a result that is only close.

## What a replay does not prove

- **That the facts are what the plan said.** `evidence.json` has the plan's hash, so someone who still has the plan can check that it is the same one.
- **That GitHub said who accepted.** The ledger has what GitHub answered. The replay checks that the result follows from it, and from the policy.
- **In a copy without names (ADR-0054), that the reasons were long enough or named a ticket.** They are gone, and the replay says so.
- **Runtime and energy of the gate itself.** They are measured or estimated during the run, not computed from the facts, so they are read from the record.

## Alternatives

- **Keep the plan, encrypted.** Whoever keeps the evidence for years would then also keep the secrets of every plan, and a key.
- **Allow a small tolerance.** It would hide exactly the small edits that a replay should find.
