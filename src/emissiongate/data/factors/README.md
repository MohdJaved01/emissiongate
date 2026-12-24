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

To move to a newer commit: change `COMMIT` and `OUTPUT` in the script so that it writes a **new** file named
with the new short SHA, point `core/factors.py` at it, run the golden tests of `docs/METHODOLOGY.md §6`, and
record the change in an ADR. Keep the old file until the ADR is accepted.
