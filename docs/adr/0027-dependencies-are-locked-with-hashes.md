# ADR-0027: Python dependencies are locked with hashes and installed with pip

- Status: accepted (2026-12-23, by the maintainer)
- Date: 2026-12-23
- Changes no invariant. It closes THREAT_MODEL B2.5.

## Context

`pyproject.toml` gives ranges, and every install resolved them afresh: about 50 packages, at whatever
version was newest that day. That included the publish job, which holds the token. A malicious or
broken release of any of them would have run there within minutes of being published, and two CI runs
of the same commit could test different code.

## Decision

- **Three lock files in `requirements/`**, compiled by `uv` from `pyproject.toml` with `make lock`:
  - `runtime.txt`: what the gate needs;
  - `dev.txt`: the same versions, plus the test tools;
  - `build.txt`: the build backend.

  Each entry is an exact version with SHA-256 hashes. One lock covers every platform and Python 3.12
  and later.
- **`pip` installs from them**, with `--require-hashes` and `--only-binary :all:`, so no package's
  `setup.py` runs. Our own package is then installed with `--no-deps --no-build-isolation`, because an
  isolated build would download an unlocked `setuptools`. CI, the reference workflows, `make setup` and
  the Codex setup script all do this, and the container image will too.
- **`pyproject.toml` keeps ranges**, for people who install EmissionGate beside other packages.
- **CI tests Python 3.12 and 3.13** from the same lock.
- **Tests keep it honest.** `test_locked_dependencies.py` fails when an install bypasses the lock, an
  entry has no hash, the lock no longer satisfies `pyproject.toml`, or the dev and runtime versions
  differ.

Not chosen:

- **`uv.lock` with `uv sync`.** Every workflow, customers' copies included, would need `uv` installed and
  pinned first. `pip` is already there and checks hashes. `uv` is needed only to change the lock.
- **pip-tools.** It locks for the platform and Python version it runs on, so several locks would be needed.

## Consequences

- A new version, security fixes included, arrives only when someone updates the lock. Dependabot
  proposes updates weekly. Whether it handles these compiled files well has to be seen in practice;
  `make lock UPGRADE=--upgrade` does the same by hand.
- `pip` itself comes with the runner's Python and is not locked.
- `pip install emissiongate` by a user still resolves the ranges. The README of a release can point to
  its lock for an exact install.
