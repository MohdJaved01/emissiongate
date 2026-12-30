# Third-party components and declarations

What EmissionGate is made of and what it uses, with licences. Tests check the licence of every Python package we ship
(ADR-0056) and that the image has the notices of the Go code in it (ADR-0059).

## Data and methodology

| Component | Use | Licence | Version / reference |
|---|---|---|---|
| Cloud Carbon Footprint (Thoughtworks) | energy coefficients, PUE, replication factors, regional annual emission factors, instance → processor mapping, vendored in `src/emissiongate/data/factors/` | Apache-2.0 | commit `f584c549ee358d5980d36513267d007ecd3ee716` |
| Ember, Yearly Electricity Data | a second published grid intensity for each AWS region outside the US, only for the range of a figure (ADR-0042); extracted into `src/emissiongate/data/factors/ember_grid.json` | CC BY 4.0 | file updated 1 Dec 2026, SHA-256 in the extract |
| US EPA, eGRID2023 revision 2, from the Power Profiler | the grid intensity of the subregion of four AWS regions in the US, only for the range of a figure (ADR-0074); extracted into `src/emissiongate/data/factors/egrid_grid.json` | MIT (the repository) | commit `f42a47a958325f134a11e609eaa6612893ad3140` |
| UK Carbon Intensity API (National Energy System Operator) | live and forecast half-hourly grid intensity for London; snapshot in `src/emissiongate/data/grid/` | CC BY 4.0 | api.carbonintensity.org.uk |
| Software Carbon Intensity specification | agent footprint formula | ISO/IEC 21031:2024 | referenced, not copied |
| GHG Protocol Scope 2 Guidance | location-based method | referenced | — |

## Models and runtime

| Component | Use | Licence |
|---|---|---|
| Ollama | local model server | MIT |
| OpenAI gpt-oss-20b (`gpt-oss:20b`) | default runtime model, both reasoning levels (ADR-0013) | Apache-2.0, plus the gpt-oss usage policy |
| Qwen 3.5 9B (`qwen3.5:9b`) | bake-off alternative | Apache-2.0 |
| Qwen 3.6 27B coding (`qwen3.6:27b-coding`) | bake-off alternative | Apache-2.0 |
| OpenTofu | `fmt`, `validate`, `plan`; the binary is in the container image, version in `Dockerfile`, source at github.com/opentofu/opentofu | MPL-2.0 |
| HashiCorp AWS provider (via OpenTofu registry) | provider schema for validation; the binary is in the container image, version in `Dockerfile`, source at github.com/opentofu/terraform-provider-aws | MPL-2.0 |
| git | reads commits; in the container image, from Debian | GPL-2.0 |
| Debian and `python:3.13-slim-trixie` | base of the container image; each package's licence is in `/usr/share/doc` | various free licences; Python: PSF |

Beside each published image `ghcr.io/mohdjaved01/emissiongate:build-COMMIT-ARCH` there is one with `-sources` at the end of
its tag. It holds the source code of OpenTofu, the AWS provider and every Debian package at the versions in the image.

OpenTofu and the provider have about 600 Go modules linked into them, under Apache-2.0, MIT, BSD, ISC and MPL-2.0. The list, the address of each
one's source and all their notices are in [`third_party/go-notices.txt`](third_party/go-notices.txt), and in the image from release 0.6.2 on.

## Test data

| Component | Use | Licence |
|---|---|---|
| trivy-checks (Aqua Security), `examples/terraform-plan/tfplan.json` at commit `ebd9a0071b037376575e81198c9ee99a9ee403fb` | a plan written by Terraform 1.9.8, unchanged, in `tests/fixtures/plans/`; not in the wheel or the image | MIT, notice in `tests/fixtures/plans/LICENSE-trivy-checks` |
| Plans of the examples of 18 modules by terraform-aws-modules (Anton Babenko and contributors) and Cloud Posse, LLC, and of the modules they call; repositories and commits in `tests/corpus/sources.json` and the manifests | made by OpenTofu from their code and shortened, in `tests/corpus/plans/`; not in the wheel or the image | Apache-2.0, text in `tests/corpus/LICENSE-apache-2.0` |

## Python libraries

| Library | Licence |
|---|---|
| duckdb | MIT |
| pandas | BSD-3-Clause |
| pydantic | MIT |
| PyYAML | MIT |
| typer | MIT |
| rich | MIT |
| httpx | BSD-3-Clause |
| Jinja2 | BSD-3-Clause |
| python-dotenv | BSD-3-Clause |
| codecarbon | MIT |
| pycountry (codecarbon needs it) | LGPL-2.1-only; unmodified and only imported; its wheel is its source code (ADR-0056) |
| certifi (httpx and requests need it) | MPL-2.0 |
| pytest, pytest-cov (dev) | MIT |
| respx (dev) | BSD-3-Clause |
| ruff (dev) | MIT |
| hypothesis (dev) | MPL-2.0 |

Every other package that these bring with them is in `requirements/runtime.txt`, and `tests/security/test_scans.py` checks its licence against a list.

## Scanners, in CI only

Gitleaks (MIT), OSV-Scanner, Grype and the OpenSSF Scorecard (Apache-2.0), CodeQL (free for public repositories), zizmor and actionlint (MIT).

## Deliberately not used

Terraform ≥ 1.6 (BUSL-1.1), PyGithub (LGPL-3.0), Llama models (community licence), Codestral
(non-production licence), Electricity Maps API data (commercial; free tier too narrow). See `docs/adr/`.

## Related work (not used)

Carbonifer (carbon estimates from Terraform plans) and Infracost (cost estimates in pull requests) address
neighbouring problems. No code from either is used. Differences are listed in `docs/GATE.md §9`.

## Development tooling

Claude Code (Anthropic) wrote all code in this repository on build day (ADR-0016, ADR-0017); OpenAI
Codex built an earlier M0 prototype that is not in this repository. Every milestone was approved by a
human before it was committed; agent instructions are in `AGENTS.md`; the augmentation log (`docs/hackathon/`) records who
did what on build day.

| Build-day tool | Use | Licence |
|---|---|---|
| uv | create the virtualenv and install the Python dependencies | MIT / Apache-2.0 |
| OpenTofu 1.13 (winget `OpenTofu.Tofu`) | local `fmt`/`validate`/`plan` | MPL-2.0 |
| Ollama 0.35 (winget `Ollama.Ollama`) | local model server for `gpt-oss:20b` | MIT |
