<!-- emissiongate-gate -->
## EmissionGate — carbon at merge time: ❌ carbon acknowledgement required

**Coverage:** 2 changed resources seen · 1 quantified · 1 not quantified · 0 not assessed


**Net change: +3,966.9 kgCO2e/yr** (range 1,615.4 – 6,318.4, assumed load) · +10,864.5 kWh/yr · cost unknown (no price for these resources)

**How sure this is:** the coefficients have no published error, so every figure is an estimate. There is no other published value to compare with.

| Resource | Change | Utilisation basis | Before | After (kgCO2e/yr) | Delta |
|---|---|---|---:|---:|---:|
| `aws_autoscaling_group.web` | changed: count 2 → 60 | **assumed** (no telemetry): CPU 50% (CCF default), GPU 50%; range 10%–90% | 136.8 | 4,103.7 (1,671.1–6,536.3) | **+3,966.9** |



**What to do.** The net increase is at or above 100.0 kgCO2e/yr, so this check fails until a human adds the label `eg/carbon-accepted` and, as the same person, submits a pull-request review (Comment or Approve) on the latest commit giving the reason. Only someone with write access can accept, and a new push needs a new review. The policy also asks: someone other than the author must accept it; the reason must have at least 10 characters. Merging is still your decision.

**Not quantified** (listed, never guessed):
- `aws_instance.odd`: instance type 'x9.mega' not in ccf\_aws\_f584c54\_all.json


**Source:** the plan your pipeline made against real state. The change is what applying it would do, so it includes changes already merged but not applied, and drift. There are no suggestions in this mode.

**Notes:** the base commit is not in the checkout, so any configuration in it was not read
<sub>Deterministic check, no LLM in CI. Operational emissions of the electricity that the resources use, location-based. Not counted: making the hardware, network traffic, and storage inside managed services. Methodology 1.2, coefficients from Cloud Carbon Footprint (`ccf@f584c54`), grid tier `annual`. Assumed figures are always shown with their range. Data origin: synthetic. This check ran in 5.7 s; its own energy ≈ 0.002 Wh (estimated, CodeCarbon; hosted runners expose no hardware counters). EmissionGate never pushes, approves or merges. Ledger run `20261228T120000Z-gate-pr7`, projections `#7`; head `aaaaaaa`.</sub>
