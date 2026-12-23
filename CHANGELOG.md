# Changelog

What changes for people who use EmissionGate. Versions follow [semantic versioning](https://semver.org);
before 1.0 a minor version may break things, and says so here. A release cannot be made without a section
in this file ([docs/RELEASING.md](docs/RELEASING.md)).

## [0.2.0]

The first release: the pull-request gate as something you can install. It is not yet for production use; see
[ENTERPRISE_READINESS.md](docs/ENTERPRISE_READINESS.md).

### Added

- **A GitHub Action** with two commands, `evaluate` and `publish`, for github.com and GitHub Enterprise
  ([how to use it](docs/USING_THE_GATE.md)). GitHub Enterprise Server is untested on a real server.
- **A container image** for amd64 and arm64 with OpenTofu and the AWS provider, signed, with provenance and an SBOM.
- **Plan-JSON mode:** the gate reads a plan your own pipeline made, with OpenTofu or Terraform ([recipes](docs/PLAN_JSON.md)).
- **Configuration** in `.emissiongate/config.yml`, and one for a whole organisation ([reference](docs/CONFIGURATION.md)).
- **`emissiongate gate --local`** and two pre-commit hooks ([how to use them](docs/LOCAL.md)).
- Annotations on the changed lines, and a check run as well as a comment.

### Changed

- The gate works without prices. Cost is then not shown, and carbon is.
- Suggestions respect protected tags, required tags and suppressions, as the sweep's pull requests already did.

### Security

- Code from a pull request is planned in a container with no network, no token and no privileges. What it leaves
  behind is treated as untrusted. The controls and their tests are in the [threat model](docs/THREAT_MODEL.md).
- Policy and configuration come from the base commit, never from the pull request.
