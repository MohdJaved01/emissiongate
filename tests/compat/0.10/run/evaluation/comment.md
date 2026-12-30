<!-- emissiongate-gate -->
## EmissionGate — carbon at merge time: ❌ carbon acknowledgement required

**Coverage:** 2 changed resources seen · 1 quantified · 1 not quantified · 0 not assessed


**Net change: +3,313.6 kgCO2e/yr** (range 1,349.4 – 5,277.9, assumed load) · +10,864.5 kWh/yr · cost unknown (no price for these resources)

**How sure this is:** the coefficients have no published error, so every figure is an estimate. With the other published values (the grid, from Ember 2025, and the processors a type may run on) the change would be between +2,839.8 and +3,313.7 kgCO2e/yr.

| Resource | Change | Utilisation basis | Before | After (kgCO2e/yr) | Delta |
|---|---|---|---:|---:|---:|
| `aws_autoscaling_group.web` | changed: count 2 → 60 | **assumed** (no telemetry): CPU 50% (CCF default), GPU 50%; range 10%–90% | 114.3 | 3,427.9 (1,395.9–5,459.9) | **+3,313.6** |



**What to do.** The net increase is at or above 100.0 kgCO2e/yr, so this check fails until a human adds the label `eg/carbon-accepted` and, as the same person, submits a pull-request review (Comment or Approve) on the latest commit giving the reason. Only someone with write access can accept, and a new push needs a new review. The policy also asks: someone other than the author must accept it; the reason must have at least 10 characters. Merging is still your decision.

**Not quantified** (listed, never guessed):
- `aws_instance.odd`: instance type 'x9.mega' not in ccf\_aws\_f584c54\_all.json


**Source:** the plan your pipeline made against real state. The change is what applying it would do, so it includes changes already merged but not applied, and drift. There are no suggestions in this mode.

**Notes:** the base commit is not in the checkout, so any configuration in it was not read
<sub>Deterministic check, no LLM in CI. Operational emissions of the electricity that the resources use, location-based. Not counted: making the hardware, network traffic, and storage inside managed services. Methodology 1.3, coefficients from Cloud Carbon Footprint (`ccf@f584c54`), grid tier `annual`; ranges also with Ember 2025 (CC BY 4.0). Assumed figures are always shown with their range. Data origin: synthetic. This check ran in 6.6 s; its own energy ≈ 0.004 Wh (estimated, CodeCarbon; hosted runners expose no hardware counters). EmissionGate never pushes, approves or merges. Ledger run `20261228T120000Z-gate-pr7`, projections `#7`; head `aaaaaaa`.</sub>
