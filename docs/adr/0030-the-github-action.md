# ADR-0030: The GitHub Action: one Action, two commands, each in the locked-down image

- Status: accepted (2026-12-23, by the maintainer)
- Date: 2026-12-23
- Settles: the publish job's egress, which ADR-0025 left open and which was to wait for the container
- Changes no invariant. It meets invariant 10 for both halves of the gate.

## Context

To use the gate today, an organisation copies two long workflows, which check out the engine, install it
and set up a sandbox. Everyone maintains a copy, and the engine runs from `main` unless they pin it. The
container image (ADR-0028) now has everything inside. What must not change is the split between the job
that plans untrusted code and the job that holds the token.

## Decision

- **One Action at the repository root, with `command: evaluate` or `publish`.** Two workflows still call
  it, because the separation is between jobs and events, which an Action cannot create by itself.
- **`evaluate`** runs the image with no network, a read-only root, no capabilities and the checkout mounted
  read-only. It fails if it is given a token. Its output is copied out only by `collect.sh`.
- **`publish`** runs the image with the token on a network that reaches `api.github.com` on port 443 and
  nothing else:
  - firewall rules on a bridge of its own allow the API's addresses and refuse everything else, the
    runner itself included;
  - there is no DNS, because Docker's resolver would answer from the host; the name comes from
    `--add-host`;
  - a probe without the token proves this first, including against a listener on the runner and by the
    firewall's own counters, and publish fails if it does not hold.

  This limits direct egress. It cannot stop code that uses GitHub's API itself, or the evidence artefact,
  as the way out; what keeps such code out is the hash-locked and pinned contents of the image.

  `restrict-egress: false` is for runners whose own network already does this.
- **Pinning the Action pins the engine.** Until an image is published, the Action builds it from its own
  commit. Afterwards each release names its image by digest. An `image` input must be a digest.
- **Nothing a container prints is a command.** Workflow commands are switched off around every container, and
  the directory to upload is fixed before the first one runs.
- **Outputs are checked on the host.** `status`, `net_kg_co2e_yr` and `coverage` reach the workflow only if
  they match a pattern. The comment is also the job summary.
- **`data-origin` is required**, so nobody's figures are mislabelled (ADR-0029).
- **CI uses it as a customer would,** on both architectures, and probes the publish network, including
  that the probe fails on an ordinary one.

## Consequences

- An adopter's workflow is a checkout and one step. The demo estate moves to it once this is merged and
  there is a commit to pin.
- Building the image takes a minute or two in each job until the release pipeline publishes one.
- The API's addresses are looked up at the start of the job, keeping only those the runner reaches: GitHub
  has many, and one can be refusing connections. If publish fails there, or anywhere before it
  can set the check, the check keeps its earlier state for that commit, or stays pending on a new one. The
  failed job is visible, and it has to be run again.
- The two workflows to copy are in `examples/workflows/`, and CI lints and tests them.
- GitHub Enterprise Server needs a configurable API host, which is the SCM adapter item.
- Not in this version: the `plan-json` mode, and choosing between the comment and the check (`report`).
- `scripts/sandbox.sh` stays for CI here and for runners without containers.
