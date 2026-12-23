# ADR-0026: Factors, default policy and other inputs ship inside the package

- Status: accepted (2026-12-23, by the maintainer)
- Date: 2026-12-23
- Amends: where ADR-0014 keeps the provider constraint (`tofu/versions.tf`)
- Changes no invariant. Invariant 5 names a new path for the same vendored factors.

## Context

The engine found its factors, default policy, provider constraint and grid snapshot relative to the
repository root. That works only for an editable install in a checkout. An installed wheel had none of
them, so the gate could not start. E2 (wheel, container image, GitHub Action) needs a package that is
complete on its own.

## Decision

Everything the engine reads by default lives in `src/emissiongate/data/` and is found with
`importlib.resources`. The files moved with `git mv` and did not change:

| Was | Now, under `src/emissiongate/data/` |
|---|---|
| `factors/` | `factors/` |
| `policy.yaml`, `suppressions.yaml` | `policy.yaml`, `suppressions.yaml` |
| `tofu/versions.tf` | `tofu/versions.tf` |
| `fixtures/grid/` | `grid/` |
| — | `defaults.env`, a copy of `.env.example`; a test keeps them identical |

- **The rules on factors do not change.** They are never edited by hand, their README travels with
  them, and CODEOWNERS covers the whole directory.
- **The package is read-only.** Outputs go to the working directory. Predictions, which used to
  default to a path beside the code, now default to `fixtures/predictions/` under it.
- **Overrides are as before:** `EG_POLICY`, `EG_FACTORS_DIR`, `EG_GRID_SNAPSHOT_DIR`, the base
  commit's `.emissiongate/`, or `policy.yaml` in the working directory outside CI.
- **`emissiongate versions-tf`** prints the provider constraint, so someone without a checkout can
  build the provider mirror.
- **Licences travel too.** The wheel carries `LICENSE`, `NOTICE` and `THIRD_PARTY.md`, which attributes
  the factors (Apache-2.0) and the grid snapshot (CC BY 4.0).
- **CI proves it.** `scripts/check_wheel.sh` runs the offline demo and the gate from an empty
  directory, with the built wheel installed in a clean environment, inside the sandbox. The
  repository is not visible there, so a file still read from it fails the run.

## Consequences

- Changing the default policy or a factor now means a new release, and a wheel's version identifies
  the factors it used.
- Older ADRs and the hackathon material name the old paths. They are left as written; the table above
  maps them.
- A workflow that mirrors providers from an engine checkout must use the new path. The reference
  workflow does, and the demo estate's copy has to change at the same time.
- The Python dependencies are not locked yet. That is the next E2 item.
