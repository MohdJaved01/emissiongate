# ADR-0056: Which licences the packages we ship may have

- Status: accepted (2026-12-28, by the maintainer)
- Date: 2026-12-28
- Builds on ADR-0006 (OpenTofu) and ADR-0011 (no PyGithub)
- Changes no invariant

## Context

ADR-0011 turned down PyGithub because it is LGPL. Nobody checked the packages that our dependencies bring with them. One of them is LGPL-2.1: `pycountry`, which codecarbon needs, and
which has been in every release.

## Decision

- **A test reads the licence of every Python package in `requirements/runtime.txt`** and compares it with a list: permissive licences, and MPL-2.0, whose terms stay with the file.
  GPL, LGPL, AGPL, BUSL, and a package that says nothing or something unknown, fail.
- **`pycountry` is an exception, by name.** We do not change it, we only import it, it is installed as a package of its own that anyone can replace, and its wheel is its source code. That is
  our reading of the LGPL, not legal advice; E8 has it reviewed. `THIRD_PARTY.md` names it.
- **An exception is a decision:** a line in the test, a line in `THIRD_PARTY.md` and an ADR.

## Consequences

- An organisation that allows no LGPL at all has to know this before it installs EmissionGate, and now can.
- The list is for Python packages. The parts of the image with other licences (Debian, OpenTofu, the provider) are declared in `THIRD_PARTY.md`, and their source code is published beside the image (ADR-0035).

## Alternatives

- **Make codecarbon optional.** The gate would then need no LGPL code, and could not state its own energy unless someone installs the extra. It is the way to go if a user's rules demand it.
- **Replace codecarbon** with our own estimate of the gate's energy. We would maintain power figures of processors, which invariant 5 lets us take only from a published source.
