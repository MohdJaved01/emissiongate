# ADR-0052: The evidence of a run: a chained ledger and one file to sign

- Status: accepted (2026-12-26, by the maintainer, in advance for E6)
- Date: 2026-12-26
- Builds on ADR-0022, ADR-0030 and ADR-0045
- Changes no invariant. Invariant 3 is why the engine neither signs nor stores

## Context

The ledger refused `UPDATE` and `DELETE`, but only through triggers in the file itself. Whoever had the file could drop them, change a row and put them
back, and nothing showed. The files beside it (result, comment, prediction) had no protection, and nothing recorded which plan, policy or image a result
came from.

## Decision

- **Each row of the ledger holds the hash of the row before it.** The first one holds a hash made from the run's id, so rows of another run do not fit.
  `emissiongate ledger verify` finds a changed, removed, inserted or reordered row, and a changed payload.
- **`evidence.json` is written last.** It has the hash of every file the run leaves, the hash of the ledger's last row, the hashes of what the run read and
  does not keep (plans, telemetry), and the engine: version, image digest, methodology and factors. Whoever signs this one file has signed all of it.
  `emissiongate evidence verify` checks it.
- **Every run is sealed**: evaluate, publish, sweep, `calibrate` and `reconcile`, also when it was refused. A publish run keeps a copy of the evaluate run it is
  about, so one directory has the whole story. That copy comes from the pull request's side: only the files an evaluate run writes are taken, by name. If they do not
  fit each other, only `evaluation.json` is kept, and the ledger says why. So what that side writes cannot make publish's own record unusable.
- **Signing and storing are outside the engine.** It has no cloud credential and no key. The Action's `evidence` command checks a run, without a token or a
  network, and an [example workflow](../../examples/workflows/emissiongate-evidence.yml) signs it with GitHub's attestations and stores it. The job that publishes never
  has the cloud credential.

## Consequences

- A hash chain does not stop someone who rewrites the whole run and all its hashes. Only a signature, or a copy they cannot reach, shows that. The commands and
  [EVIDENCE.md](../EVIDENCE.md) say so.
- The signature says that the customer's workflow saw this file. It does not say that the evaluate job was honest: see the residual risks in
  [THREAT_MODEL.md](../THREAT_MODEL.md).
- One directory holds one run. `calibrate` and `reconcile` refuse an `--out` that already has a ledger.
- A ledger from 0.5.0 or before has no chain. `ledger verify` says that it cannot be checked, which is not a pass.

## Alternatives

- **Sign in the engine.** It would need a key or an identity token in the container that reads the pull request's data, and a network connection to a signing service.
- **A Merkle tree or a transparency log of our own.** It would allow a proof for one row without the others. Nobody has asked for that, and a run is small.
