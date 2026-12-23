# ADR-0034: The gate before a push: same check, trusted inputs, informs by default

- Status: accepted (2026-12-23, under the maintainer's standing approval for E2)
- Date: 2026-12-23
- Builds on ADR-0014 (provider mirror), ADR-0019 (trusted inputs), ADR-0028 (the image) and ADR-0033 (configuration)
- Changes no invariant

## Context

A developer learned what a change costs only after opening a pull request. `make gate` worked only inside
this repository, and `gate --estate-dir` needed three paths and read a `.env` file from the working directory.

## Decision

- **`emissiongate gate --local` is the same check**, on the commit that would be pushed against its merge
  base with the default branch. There is no second engine and no shortcut in the figures.
- **It trusts the repository no more than CI does.** A developer also checks out other people's branches. So
  no `.env` is read, the configuration comes from the merge base, and a tool or data path inside the
  repository is refused. Nothing in the repository is run: the hook starts Python with `-I`, and on Windows programs
  are not looked up in the current directory. Results and the provider mirror are in one folder per user.
- **It informs.** Exit 0 for every verdict, 1 only with `--strict`, 2 when it could not run. A hook that
  blocks by default gets removed; the check on the pull request is the one that counts.
- **It ends at once when no infrastructure file changed**, since it runs on every push.
- **Two pre-commit hooks**, both at the pre-push stage: one builds the image from the pinned Dockerfile and
  needs only Docker, one uses the developer's own OpenTofu.

## Consequences

- The Docker hook checks the current commit, whatever is pushed: pre-commit passes a container no environment. The
  Python hook checks the pushed commit.
- Local figures can differ from the pull request's: other telemetry, no organisation file, and a base that moved.
- Locally the plan runs without the sandbox of CI (bubblewrap or the locked-down container). The screen of the
  code, the offline provider settings and the empty environment still apply (ADR-0023, ADR-0024).
- A change that is only in a file that the code reads, such as a template, is not noticed. The check on the
  pull request has the same filter in the example workflow.
