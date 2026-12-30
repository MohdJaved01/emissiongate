# Vendored factors

`ccf_aws_f584c54_all.json` is extracted by `scripts/extract_factors.py` from Cloud Carbon Footprint
(Apache-2.0) at commit `f584c549ee358d5980d36513267d007ecd3ee716` (ADR-0036). Its `_provenance` has the
SHA-256 of each source file:

- `packages/aws/src/domain/AwsFootprintEstimationConstants.ts` — PUE, memory/network/storage
  coefficients, min/max watts per processor, replication factors, regional annual factors
- `packages/core/src/FootprintEstimationConstants.ts` — US NERC subregion factors
- `packages/aws/src/lib/AWSInstanceTypes.ts` — vCPU, memory, processor and GPU mapping, burstable baselines,
  Redshift node types
- `packages/core/src/compute/ComputeProcessorTypes.ts` — processor display names
- `packages/aws/src/lib/AWSRegions.ts` — region names

Do not edit it by hand. To make it again, or to check it (network, a human runs the download):

```bash
base=https://raw.githubusercontent.com/cloud-carbon-footprint/cloud-carbon-footprint/f584c549ee358d5980d36513267d007ecd3ee716
mkdir ccf && for f in aws/src/domain/AwsFootprintEstimationConstants aws/src/lib/AWSInstanceTypes \
  aws/src/lib/AWSRegions core/src/FootprintEstimationConstants core/src/compute/ComputeProcessorTypes; do
  curl -sSfL "$base/packages/$f.ts" -o "ccf/$(basename "$f").ts"
done
python scripts/extract_factors.py ccf --check
```

## The second values for the grid

`ember_grid.json` has one more grid intensity for each region outside the US: Ember's latest year for the country. It is used
only for the range beside a figure, never in place of CCF's value (ADR-0042). `scripts/extract_grid.py` makes it:

```bash
curl -sSfL -o ember.csv \
  https://files.ember-energy.org/public-downloads/generation/outputs/release_generation_yearly_global.csv
python scripts/extract_grid.py ember.csv --retrieved YYYY-MM-DD
```

Ember updates that file twice a month under the same name, so an old one cannot be downloaded again. The extract keeps the
SHA-256 and the date of the file it was made from.

`egrid_grid.json` has a second value for four US regions (ADR-0074): the rate of the subregion that the region is in, from EPA's
eGRID2023. Cloud Carbon Footprint's US values are of the same edition, for larger areas. EPA publishes it in the repository of its Power Profiler, so it can be downloaded again:

```bash
curl -sSfL -o subregion.json \
  https://raw.githubusercontent.com/USEPA/power-profiler/f42a47a958325f134a11e609eaa6612893ad3140/app/data/subregion.json
python scripts/extract_egrid.py subregion.json --check
```

For a new edition, change `COMMIT`, `SHA256` and the name of the edition in the script.

## A newer commit of Cloud Carbon Footprint

To move to a newer commit: change `COMMIT` and `OUTPUT` in the script so that it writes a **new** file named
with the new short SHA, point `core/factors.py` at it, run the golden tests of `docs/METHODOLOGY.md §6`, and
record the change in an ADR. Keep the old file until the ADR is accepted.

Once a month, `.github/workflows/factors.yml` compares the sources with these files and opens an issue if one has changed
(ADR-0044).
