# Methodology

How EmissionGate turns usage into kWh and kgCO2e, how it values each intervention, and how it
measures its own footprint.

**Version 1.3** (30 December 2026). Every comment, check, ledger and prediction names it; the history is in §8.

Every coefficient here comes from
`src/emissiongate/data/factors/ccf_aws_f584c54_all.json`, which `scripts/extract_factors.py` extracts from
Cloud Carbon Footprint (Apache-2.0) at commit `f584c549ee358d5980d36513267d007ecd3ee716` (ADR-0036). Do not
type coefficients into code — load them. The second grid values of §3c are Ember's and, for the US, EPA's,
from `ember_grid.json` and `egrid_grid.json` beside it.

## 0. Scope

A figure is the emissions of making the electricity that the resource and its share of the data centre's overhead
(PUE) use, **location-based**: with the average of the grid it is on (GHG Protocol Scope 2 Guidance). For AWS this is
Scope 2. For the customer, who buys a service, it is part of Scope 3, category 1 (purchased goods and services).

| | In a figure? | Why |
|---|---|---|
| Electricity of CPUs, GPUs, memory above 4 GiB a vCPU, and block storage | yes | CCF has coefficients |
| Data-centre overhead | yes | CCF's average PUE, the same in every region |
| Network traffic | **no** | a plan does not say how much there will be |
| Storage inside a managed service, and services billed by use | **no** | named as "not assessed" or in §7 |
| Making the hardware (embodied) | **no** | see below |
| Making and moving the fuel, and losses in the grid | **no** | AWS counts it as Scope 3.3; CCF's grid factors are, as far as we can tell, of power stations only |
| Market-based figures: contracts, certificates, AWS's own purchases | **no** | they need contracts that only the customer has |

**Embodied emissions.** CCF publishes some for AWS, for each instance type and over four years of use. They are not
extracted: they are for a whole server, shared out by vCPU, and nobody has reviewed them here. A figure without them is
too low as a total. For a comparison it can also point the wrong way, for example where fewer but newer machines are used.

**What it is for.** To compare a change with what was there before, at review time. It is not an inventory: for a
sustainability report use the provider's own figures (§4). No figure here may be reported as measured. What may be said with one:
[CARBON_CLAIMS.md](compliance/CARBON_CLAIMS.md).

## 1. Energy per resource

For a resource over `hours` with average CPU utilisation `u_cpu` and GPU utilisation `u_gpu` (0..1):

```
cpu_watts    = vcpu × (min_w_cpu + u_cpu × (max_w_cpu − min_w_cpu))        # watts per vCPU, CCF
gpu_watts    = gpu_count × (min_w_gpu + u_gpu × (max_w_gpu − min_w_gpu))   # watts per GPU, CCF
mem_watts    = max(0, memory_gib − 4 × vcpu) × memory_kwh_per_gb_hour × 1000   # EG-simplification-1
it_watts     = cpu_watts + gpu_watts + mem_watts
wall_watts   = it_watts × pue                                            # pue = 1.135
kwh          = wall_watts × hours / 1000

storage_kwh  = tb × coef_wh_per_tb_hour × replication × pue × hours / 1000  # ssd 1.2, hdd 0.65
network_kwh  = gb_transferred × 0.001 × pue
```

When an instance maps to several processors (e.g. Cascade Lake + Skylake), average their min and max
watts, as CCF does. For a processor that CCF names but does not rate (`m6i`, `i3`, `a1` among others), CCF
uses a constant that it calls its average, 0.74 and 3.5 W per vCPU; so does this engine, and the comment says it. (The 20 processors
in our file have a mean of 1.01 and 3.81 W. We use the constant that CCF publishes.)

A node of a managed service is counted as the EC2 type in its name: `db.r5.large`, `cache.r5.large`,
`ml.r5.large`, `r5.large.search`, `kafka.m5.large` and `express.m7g.large` have the vCPU, memory and
processor of `r5.large`, `m5.large` or `m7g.large`. CCF reads RDS, ElastiCache and Kafka usage the same way. For
SageMaker and MSK Express it takes the same vCPU but does not recognise the processor or GPU, and uses its
average; the type's own watts are used here.

Two kinds of node have no EC2 type. A Fargate task has the vCPU and memory of its task definition, and CCF's
average processor, as in CCF; so has a Redshift node, with the vCPU and memory of CCF's table (ADR-0038). Fargate's
memory uses the coefficient for memory here; CCF counts those gigabyte-hours as SSD storage, which is far less.

Some types that CCF lists have an accelerator that CCF does not rate (`inf`, `trn`, `dl`, `f`, `vt` and the
fractional `g6f`). Their CPU alone would look like the whole machine, so they have no figure:
"not quantified". So do the Apple types (`mac2` and later): CCF's 6.8 to 39 W for them looks like a whole
machine's power, and per vCPU it would be counted 8 times or more.

Annualisation: `kwh_yr = kwh_window × 8760 / window_hours` for steady patterns. For patterns with a
schedule, use the observed hourly activity mask over the look-back window (35 days).

## 2. Emissions

```
kg_co2e = kwh × g_per_kwh / 1000
```

Grid intensity has three tiers. The tier used is stamped on every figure.

| Tier | Source | Resolution | Coverage | Used for |
|---|---|---|---|---|
| `live` | UK Carbon Intensity API (regional, London) | half-hourly, 48h forecast | `eu-west-2` only | choosing tonight's time-shift window |
| `snapshot` | `src/emissiongate/data/grid/uk_london_*.json` (7 days history + 48h forecast) | half-hourly | `eu-west-2` only | time-shift savings; offline fallback for `live` |
| `annual` | CCF region factor in the vendored factors file | annual | all AWS regions | **all annual resource totals** |

Decision (ADR-0007): annual resource totals use the `annual` tier everywhere, so regions are compared on
one basis. Half-hourly data is used where it changes a decision — when to run deferrable work.

Examples from the vendored file (g/kWh): us-east-1 365.128 (NERC SERC), us-west-2 298.650 (WECC),
eu-west-1 305.0, eu-west-2 305.0, eu-north-1 8.0, ap-south-1 951.82.

## 3. Savings per intervention

All savings are annual, location-based, and computed in `core/`. The sweep's cost savings use the
customer's own price for the type in the region of the resource, from `prices.json`, and name its source and date. If a price is
not known the saving is "unknown", and has no rank by cost. The demo uses synthetic list prices, labelled synthetic (ADR-0067).

What a resource runs in a year is `sum(running) / hours × 8760` over the last whole weeks of the look-back window, because a part of a week
has too many or too few weekends. With less than a week it is all hours. `running` is the mean number in the hour and not rounded: one instance for 25 minutes is 0.417.
The hours of a single machine begin with its first value, so it is taken to run on as since then. With less load than `thresholds.min_datapoints` hours there is no figure. A Multi-AZ database counts twice,
as in §3d. An hour without a value for the load is no evidence: it does not count as a datapoint, and as active for a schedule.

| Template | kWh saving | Notes |
|---|---|---|
| `rightsize` | `kwh(old, u) − kwh(new, u × vcpu_old / vcpu_new)` | new utilisation capped at 1.0; rejected if new p95 > `rightsize_target_p95_max` |
| `schedule` | energy at the load outside the mask, for `instance-hours now − size × hours on` | at zero size outside the hours, see below |
| `graviton` | `kwh(x86, u) − kwh(arm, u)` | EG-simplification-2: equal work per vCPU; arm64 build effort not modelled, stated in PR |
| `storage_tier` | `kwh(class_old) − kwh(class_new)` | under CCF both S3 Standard and archive classes use the HDD coefficient → **≈ 0 kWh** |
| `time_shift` | kWh unchanged; `kg = kwh_job × (I_now − I_new)` | only where `live`/`snapshot` data exists; ΔI from the 7-day mean per half-hour slot, not one night's forecast |

**`schedule`.** The activity mask has 168 hours, Monday 00:00 first, in the time zone of the region, because working hours follow the
clock of the place and not UTC. The fix sets one size for all hours that are on. So a group whose size varies in more than 5% of those hours
gets no schedule: held at its peak all day it could use more than it saves. Neither does one that is off outside the mask already.
By hand: 10 × m5.2xlarge for 50 hours a week and 2 for the other 118 are 736 instance-hours. The fix keeps 500, so 236 a week go,
12,305.7 a year. In eu-west-1 at 2% load that is 75.958 kWh and 23.167 kg, not what 10 machines would use in 118 hours.

**`time_shift`** is only for a job at one time of every day, because the new time has no weekday.

`storage_tier` is deliberately kept honest: it is a large cost saving and, under this methodology, almost
no carbon saving. It is the clearest demonstration that ranking by carbon and ranking by cost disagree.
Do not tune coefficients to make it look better.

EG-simplification-3: rightsizing across GPU types keeps GPU utilisation unchanged, which overstates the
saving (a smaller GPU runs hotter). Such candidates are marked `confidence: low`.

## 3b. Projection for proposed changes (PR gate)

The gate compares two configurations, so for some resources there is no utilisation yet.

| Case | Utilisation used | Label |
|---|---|---|
| existing resource with telemetry, unchanged shape | observed (35-day window) | `observed` |
| capacity change | `u_new = min(1, u_old × count_old / count_new)` — total work held constant | `observed, projected` |
| instance type change | `u_new = min(1, u_old × vcpu_old / vcpu_new)` | `observed, projected` |
| new resource, no telemetry | CPU `default_cpu_utilization` = 0.50 (CCF's `AVG_CPU_UTILIZATION_2020`); GPU 0.50 (no published default); band 0.10–0.90 | `assumed` |
| the same, burstable type (`t2`, `t3`, `t3a`, `t4g`) | CPU at the type's baseline from CCF (for example `t3.medium` 0.20), the load its credits can sustain; the band is made wider when the baseline is outside it | `assumed` |
| existing resource, no telemetry | the load of its present type, as above, for both sides, whatever changes: a load for each type would show a change of assumption as a change of the machine | `assumed` |
| removed resource | current observed energy, as a negative delta | `observed` |

**Several types (ADR-0038).** A group with a mixed instances policy, or an EKS node group with several types, runs one
of them or a mix. With `n_t` instances of type `t`, for the types `T` it may run:

```
kg         = mean over T of kg(t, n_t, u)              # EG-simplification-5
range      = min over T of kg(t, n_t, u_low)  …  max over T of kg(t, n_t, u_high)
u          = mean over T of the assumed load of t      # one load for both sides, as above
delta range= min … max of kg(after) − kg(before), over u_low, u, u_high and every pair of types
```

Where both sides have the same types, in any order, a pair is one type with itself. `n_t` is the group's size, divided by
the type's weight and rounded up if the policy has weights. A resource with several groups of nodes, such as data and
master nodes, is the sum of its groups, each with the load of its own types. All of it is `assumed`, and telemetry
is not used: it would be the load of nodes whose type is not known.

**The range of a pull request** is the sum of each row's lowest and of each row's highest change. The rows need not
have the same load, so the range can be wide, but the net is always inside it.

**How many.** A Multi-AZ database counts twice, as in CCF, and a Multi-AZ DB cluster three times. A standby has the
load of the database it copies and takes no work from it: adding one to a measured database doubles its energy. An ElastiCache
replication group has `shards × (1 + replicas)` nodes.

Hours come from `aws_autoscaling_schedule` recurrences (24×7 when none). Each weekly time sets a size that holds until
the next one. Over one week, `instance hours = Σ size × (next time − this time)`; the count is the largest size, and
`hours = instance hours / count`, scaled by 8760 / 168. Example: 4 on Monday 08:00, 0 on Friday 20:00 is 108 hours a
week, 5,631 a year. With several sizes besides 0, a measured load is not used (the figure is `assumed`): it does not
say at which size it was measured. An action without a recurrence happens once and is no part of a year; a group with
only such actions is "not quantified". Anything else (monthly, two
time zones, two sizes at one time, an end time) has no known hours, so the group is "not quantified". So is a
scheduled size outside the bounds that hold at that time: the action's own `min_size` and `max_size`, or the
group's when no action changes them. A `start_time` in the future is ignored: the figure is for a full year
of the schedule. While a schedule applies, the group's size is the scheduled one; otherwise it is
`desired_capacity`, kept within `min_size` and `max_size` as AWS does (ADR-0031). Totals use the annual tier,
like the sweep. Assumed figures are always published as central value plus range, never as a bare number.
After deploy, `emissiongate calibrate` compares the prediction with the measured load (§3d).

Cost is shown beside the carbon and decides nothing. When a price is missing, the resource's cost is
**unknown**: never zero, and never a reason to withhold its carbon figure (ADR-0029). A sum over resources
with an unknown cost says how many are missing. A missing energy coefficient or grid intensity is
different: without it there is no carbon figure, and the resource is "not quantified".

The yearly cost is price × count × hours for compute, and price × GB × 12 for volumes. The price is that of the
resource's own region, from one of these (ADR-0043). The comment names which one.

| Source | What the price is |
|---|---|
| AWS's public price list | on demand, Linux, shared tenancy, nothing pre-installed |
| the customer's billing export (CUR 2.0) | effective cost ÷ hours, with reservations and savings plans shared out |
| the demo | synthetic |

Every comment and check states the data origin that the workflow declares with `EG_DATA_ORIGIN`
(`synthetic` or `customer`), or "not declared". It has no default.

## 3c. How sure a figure is

CCF gives no error for its coefficients, so this document has none to give, and does not make one up. What can be said is
how far the published values are apart. A comment shows this range for the net change, and for each change with a measured
load where the range is wider than 0.05 kg:

```
range = min … max of kg(after) − kg(before)
        over the processors that the type may run on, and over the sources for the grid
```

- **Processor.** `r5.large` runs on Cascade Lake or Skylake. The figure uses their mean, the range each of them. For a
  processor that CCF does not rate (`m6i`), the figure uses CCF's average and the range goes from the lowest to the highest that it does
  rate. That is wide, and it is what is known. Apple's are left out: they are of a whole machine (ADR-0036).
- **Grid.** CCF's value and a second one: Ember's latest for the country, or in the US that of EPA's eGRID for the smaller part of the grid that the region
  is in (ADR-0074). Both sides of a change always have the same source, so a move between the US and another country has only CCF's. So have the GovCloud
  regions: AWS does not say in which state they are.
- **One unknown is one unknown.** If a type stays the same, or changes to one with the same list of processors, the processor is the same on both sides.
  A mix of types is treated so only if all its types stay the same. Two families whose processor CCF calls "Unknown" do not have the same one.
- The range of a pull request is the sum of the lowest and the sum of the highest, so it is on the safe side.

The load is not in this range. If nobody measured it, the figure is `assumed` and has a range for that too (§3b). A range
of no width means that there is no second published value that fits both sides of the change. It does not mean that the figure is exact. The
ranges decide nothing: thresholds are compared with the figure.

**The sources for the grid.** CCF's regional values have no year in its files; ours are its newest version. [It says](https://github.com/cloud-carbon-footprint/cloud-carbon-footprint/blob/f584c549ee358d5980d36513267d007ecd3ee716/microsite/docs/HowItWorks/Methodology.md)
that they are from the European Environment Agency for Europe, from Carbon Data Intelligence for other countries, and from EPA's eGRID2023 for the US. Ember's count the whole
life cycle of each power source; CCF's are, as far as we can tell, of what the power station emits. So Ember's are expected to be higher where the grid is clean. They
are never used in place of CCF's.

**In the US both values are EPA's**, of the same edition, eGRID2023. They are *CO2e total output emission rates*: what the power stations in an area emit, divided by what they generate.
CCF takes the large NERC regions, so California and Oregon have the same value. It holds that they fit what a data centre consumes better than the smaller
subregions. The range has the subregion too. So in the US the range shows the choice of area, and not whether two sources agree. EPA publishes the rates in lb/MWh, and
`g/kWh = lb/MWh × 0.45359237`.

The regions where the two values differ by more than a quarter:

| Region | Country | CCF, g/kWh | The other | The other / CCF |
|---|---|---:|---:|---:|
| eu-central-2 | Switzerland | 368 | 39.049 (2025) | 0.11 |
| eu-north-1 | Sweden | 8 | 35.579 (2025) | 4.45 |
| eu-west-3 | France | 74 | 41.224 (2025) | 0.56 |
| me-south-1 | Bahrain | 505.49 | 902.477 (2024) | 1.79 |
| sa-east-1 | Brazil | 63.98 | 109.218 (2025) | 1.71 |
| ca-central-1 | Canada | 115.41 | 191.587 (2025) | 1.66 |
| ca-west-1 | Canada | 115.41 | 191.587 (2025) | 1.66 |
| ap-south-1 | India | 951.82 | 665.68 (2025) | 0.70 |
| ap-south-2 | India | 951.82 | 665.68 (2025) | 0.70 |
| eu-west-2 | United Kingdom | 305 | 218.001 (2025) | 0.71 |
| me-central-1 | United Arab Emirates | 365.2 | 469.657 (2025) | 1.29 |
| us-west-1 | US, California | 298.650 | 195.037 (subregion, 2023) | 0.65 |
| us-east-1 | US, Virginia and Carolina | 365.128 | 270.489 (subregion, 2023) | 0.74 |

Two of CCF's values look like mistakes there: Zurich (`eu-central-2`) has Germany's, and London (`eu-west-2`) has Ireland's.
Calgary (`ca-west-1`) has the average of Canada in both sources, so its range does not show that Alberta's grid is another one.
These are questions for the review.

## 3d. Was the prediction right?

`emissiongate calibrate` compares what the gate predicted for a resource with an estimate at the load measured after deploy
(ADR-0045).

- **At the measured load** is the same formula and the same factors, at the mean load of the hours after the deploy, weighted by the
  number of instances in each hour, and with the mean number of instances that ran. It is scaled to a year. It is still an
  estimate: only the load was measured.
- The hours end at the next deploy of the same resource, if there is a prediction for it. A change that the gate has not seen is not known.
- A series counts a Multi-AZ database once. Its standby is added.
- A resource that never ran is 0 kg and −100%. For a type with a GPU, a series without the GPU's load is not used.
- **Error** = (at the measured load − predicted) ÷ predicted. So it is an error of the load and of the number of instances. It says nothing about
  the factors: they are the same on both sides. For those, see §4.
- At least 500 hours are needed (`thresholds.min_datapoints`). A year is estimated from those weeks, so a season is not in it.
- A prediction made with other factors or another version of these rules is listed and not compared.
- The summary has the median error by basis (`assumed`, `observed_projected`, `observed`), and for `assumed` how many were inside
  the published range. This is the evidence for or against the 50% default.

Example, with G1 and G5: two `g5.2xlarge` were predicted at the assumed 50%, `683.517` kg, range `263.097` to `1103.937`. One ran, at 5% CPU
and 4% GPU: `100.371` kg. The error is −85.3%, outside the range.

## 4. Reconciliation

**With a customer's data.** `emissiongate reconcile` puts our figure for a bill beside AWS's own, by month, region and service
(ADR-0046). It reads two exports that the customer already has: the Cost and Usage Report 2.0, and AWS's carbon emissions export.

- **Ours:** the instance-hours and volumes on the bill × the factors of §1 and §2. A bill does not say how busy a machine was, so the
  load is the assumed one with its range (§3b).
- **AWS's:** location-based Scope 2 (`total_scope_2_lbm_emissions_value`), for EC2 and RDS. It is the figure closest to our scope:
  electricity in use, with the average of the local grid.
- Only accounts that are in both files are compared. Hours of types without a coefficient are counted and shown.
- **Nothing is adjusted to agree.** We report if AWS's figure is inside our range.

Reasons for a difference:

| Reason | Effect |
|---|---|
| the real load is not 50% | either way; this is what our range is for |
| AWS measures its machines and shares their energy among customers; we use public benchmarks of the processor | either way |
| AWS counts all of the service, also what we have no figure for: snapshots, and the storage of databases | AWS is higher |
| the PUE of the data centre: we use 1.135 for all of them | either way |
| another grid intensity or year for the region | either way (§3c) |
| types without a coefficient, and clusters whose number of instances is not on the bill | ours is lower |

**On the demo estate.** The sweep compares the bottom-up monthly total with a CCFT-shaped monthly total and reports the variance
per region. **In this synthetic project the CCFT totals are generated with a seeded bias** to exercise the
code path; they are not an independent check. AWS's carbon emissions export is a separate estimate by the
provider (above). The report must say this in the reconciliation section.

## 5. The agent's own footprint (SCI)

```
SCI = (E × I + M) / R           ISO/IEC 21031:2024
```

| Term | How | Label in report |
|---|---|---|
| E | `codecarbon.EmissionsTracker(tracking_mode="machine")` wraps the run; covers the Ollama process on the same machine | `measured` if RAPL / powermetrics / NVML; `estimated` if TDP fallback |
| I | codecarbon's grid intensity for the machine's country; CCF `ap-south-1` shown as a cross-check when in India | sourced |
| M | `EG_DEVICE_EMBODIED_KG_CO2E × run_seconds / (EG_DEVICE_LIFESPAN_YEARS × 31_536_000)` | `not declared` when unset — never defaulted |
| R | one estate scan; also per accepted recommendation | counted |

Also reported: **payback ratio** = annual kgCO2e avoided by merged PRs ÷ kgCO2e per run (and the same
with proposed PRs, labelled as such); **marginal LLM energy** = E(local mode) − E(offline mode) for the
same seed; tokens by model, cache hits, LLM calls, tool calls, repair attempts, first-attempt plan
success rate.

If the model runs on another machine, at a hosted endpoint or on a remote Ollama server, E does not include inference.
The report then says "inference energy not measured", SCI is incomplete, and no payback ratio is given (ADR-0071). The same holds for a
run with `--resume` that took fixes of a stopped one: their energy is in that run's E.

## 6. Golden values (tests must match to 3 decimal places)

Computed from `src/emissiongate/data/factors/ccf_aws_f584c54_all.json` with the formulas above.
G16 and G17 also use `ember_grid.json`, G18 and G19 `egrid_grid.json`.

Savings and deltas are differences of the published before/after values, each rounded to 3
decimals. The unrounded difference can differ by up to 0.001 (G2 36.4384, G3 96.6246, G6 +59.1945 and
−232.2165); reports publish the difference of the rounded values; tests check
both (clarified 5 Oct 2026 in M3; no formula changed).

**G1 — idle GPU inference instance.** `g5.2xlarge` (8 vCPU AMD EPYC 2nd Gen, 1× Nvidia A10G, 32 GiB),
u_cpu 0.05, u_gpu 0.04, us-east-1, 8760 h.
`it_watts 27.648`, `wall_watts 31.3805`, `kwh 274.893`, `kg_co2e 100.371`.
Scheduled to 60 h/week: `kwh 98.176`, `kg 35.847` → saving **64.524 kgCO2e/yr per instance**.

**G2 — Graviton migration.** `m5.2xlarge` (8 vCPU Skylake) at u 0.60, eu-west-1:
`it 21.632`, `wall 24.5523`, `kwh 215.078`, `kg 65.599`.
`m7g.2xlarge` (8 vCPU Graviton3) at u 0.60: `it 9.616`, `wall 10.9142`, `kwh 95.608`, `kg 29.160`.
Saving **36.439 kgCO2e/yr per instance**.

**G3 — database rightsize.** `db.r5.4xlarge` (16 vCPU, 128 GiB) at u 0.05, us-east-1:
`it 38.232` (of which memory 25.088), `wall 43.3933`, `kwh 380.125`, `kg 138.794`.
`db.r5.xlarge` (4 vCPU, 32 GiB) at u 0.20: `it 11.616`, `wall 13.1842`, `kwh 115.493`, `kg 42.170`.
Saving **96.624 kgCO2e/yr**.

**G4 — storage.** 8 × 0.5 TB orphaned EBS (SSD, replication 2), us-east-1: `kwh 95.449/yr`, `kg 34.851/yr`.
40 TB S3 Standard (HDD, replication 6), eu-west-2 annual: `kwh 1551.046/yr`, `kg 473.069/yr`;
tiering to an archive class: **≈ 0 kg saving** under this methodology.

**G5 — gate, new GPU fleet (assumed).** 2 × `g5.2xlarge`, us-east-1, 24×7, CPU = GPU utilisation:
0.10 → `kwh 720.560`, `kg 263.097`; 0.50 → `kwh 1871.993`, `kg 683.517`; 0.90 → `kwh 3023.425`, `kg 1103.937`.

**G6 — gate, scale-out (observed, projected).** `m5.2xlarge` 6 → 10, eu-west-1, u 0.60 → 0.36:
base `kwh 1290.470`, `kg 393.593`; head `kwh 1484.549`, `kg 452.788`; delta **+59.195**. Suggested
`m7g.2xlarge` × 10 at u 0.36: `kwh 723.185`, `kg 220.571` → **−232.217** vs head.

**G7 — gate, region move (observed).** 4 × `c5.2xlarge` at u 0.80 for 730 h/yr: eu-west-2 `kwh 89.987`,
`kg 27.446` → eu-north-1 `kg 0.720`; delta **−26.726**.

**G8 — gate, burstable type (assumed).** 1 × `t3.medium` (2 vCPU Cascade Lake, baseline 0.20), eu-west-1,
24×7: 0.10 → `kg 6.229`; 0.20 → `it 2.728`, `wall 3.0963`, `kwh 27.123`, `kg 8.273`; 0.90 → `kg 22.580`.

**G9 — gate, unrated processor (assumed).** 1 × `m6i.xlarge` (4 vCPU at CCF's average 0.74–3.5 W), eu-west-1,
24×7: 0.10 → `kg 12.324`; 0.50 → `it 8.480`, `wall 9.6248`, `kwh 84.313`, `kg 25.716`; 0.90 → `kg 39.107`.

**G10 — gate, type change without telemetry (assumed).** 1 × `m5.large` → `t3.large`, eu-west-1, 24×7, both at
the present type's 0.50: `kg 14.283` → `kg 14.404`; delta **+0.121**.

**G11 — gate, several types (assumed).** 2 × one of `m5.large`, `m5a.large`, `m6i.large`, eu-west-1, 24×7: each alone is
`kg 28.566`, `20.924`, `25.716` at 0.50, so `kg 25.069`, range `11.633` (`m5.large`, 0.10) to `45.500` (`m5.large`, 0.90).
From 2 × `m5.large` to that mix: delta **−3.497**, range `−16.084` (`m5a.large`, 0.90) to `+0.801` (`m5a.large`, 0.10).

**G12 — gate, standby (assumed).** `db.r5.large` in eu-west-1 becomes Multi-AZ: 1 → 2 instances at 0.50, `kg 23.854` → `47.707`;
delta **+23.854**.

**G13 — gate, Fargate (assumed).** 2 tasks of 1 vCPU and 8 GB, eu-west-1, at the average processor (0.74–3.5 W): per task
`cpu 2.12`, `mem 1.568`, `wall 4.1859`; together at 0.50 `kg 22.368`; 0.10 → `15.672`; 0.90 → `29.063`.

**G14 — gate, managed services (assumed).** 2 × `ra3.xlplus`, eu-west-1, at 0.50: `kg 89.471`. A domain of 3 × `r6g.large.search` and
3 × `m6g.large.search` masters: `kg 48.180 + 19.651 = 67.831`.

**G16 — range of a measured change.** G6 (one rated processor), eu-west-1, 305 g/kWh in CCF and 261.386 in Ember: `+59.195`, range
`+50.730` to `+59.195`.

**G17 — range of an unrated processor.** G9's `m6i.xlarge` at 0.50, `kg 25.716`: from 1.08 W a vCPU (AMD EPYC 2nd Gen) with Ember's grid,
`11.227`, to 6.32 W (EPYC 5th Gen) with CCF's, `76.661`.

**G18 — range of two processors.** 1 × `r5.large`, us-east-1, at 0.50: Skylake 2.355 W a vCPU, `kg 28.483`; Cascade Lake 2.375 W, `kg 28.629`.
With the subregion's 270.489 g/kWh the first is `21.101`, so the range is `21.101` to `28.629`. In `us-gov-east-1`, with the same value of CCF and no second one, it is
`28.483` to `28.629`. (Until version 1.3 that was the range of `us-east-1` too.)

**G19 — range in a US region.** G5 at 0.50, `kwh 1871.993`, one rated processor: `kg 683.517` with CCF's 365.128 g/kWh; the subregion has 596.326 lb/MWh, which is
270.489 g/kWh, `506.353`. Range `506.353` to `683.517`.

**G15 — gate, a week with three sizes.** Weekdays 4 from 08:00, 2 from 18:00, 0 from 22:00: 240 instance hours a week, so 4 for
60 hours a week, `3128.571` hours a year.

### Scale check

Per-resource figures are tens to low hundreds of kgCO2e per year. That is what the published
coefficients say, and the project reports it as it is. Present totals per estate and "per 1,000
resources" in the pitch; never inflate a per-resource figure.

## 7. Declared simplifications

- **EG-simplification-1** — memory energy counted only above 4 GiB per vCPU, as a proxy for memory not
  already inside SPECpower-derived per-vCPU watts. CCF uses a more detailed per-processor baseline
  (`MEMORY_BY_COMPUTE_PROCESSOR`, vendored but unused in v1).
- **EG-simplification-2** — Graviton migration assumes equal work per vCPU.
- **EG-simplification-3** — cross-GPU-type rightsizing keeps GPU utilisation unchanged.
- **EG-simplification-4** — a burstable type's idle power is counted for all its vCPUs. CCF scales the vCPU
  hours by baseline ÷ 0.50 instead, idle power included, so its figure for these types is lower
  (`t3.medium` at its baseline: 27.1 kWh a year here, 18.9 in CCF).
- **EG-simplification-5** — where AWS picks one of several types, each is as likely as the next, and the
  standby of a database has the load of the instance it stands by for.
- Storage inside a managed service (database, search, cache volumes) is not counted.
- Hourly averages hide sub-hour peaks. Embodied carbon of cloud
  hardware is excluded.

## 8. Versions

The version changes when the same input can give another figure or range. New instance types and regions do not change it: the
factors have their own version.

| Version | Date | What changed |
|---|---|---|
| 1.3 | 30 Dec 2026 | the range of a figure in four US regions also covers EPA's value for the subregion (§3c, ADR-0074). No figure changed, and no threshold uses the range. The range of G18 changed. Older runs are replayed without it |
| 1.2 | 29 Dec 2026 | the sweep on a customer's own data (§3): instance-hours of whole weeks, with a mean number of instances that is not rounded; no figure with too few hours. What the own footprint leaves out is named, and then there is no payback (§5). In the gate only hours with a known load count towards `min_datapoints`; from the same facts its figures are as in 1.1, so older runs can still be replayed. No figure of §6 changed |
| 1.1 | 26 Dec 2026 | scope written down (§0); a range from the other published values (§3c, ADR-0042); prices from the customer's files (§3b); comparison after deploy (§3d) and with AWS's report (§4). A series must have the load of a GPU, and only its last 35 days count. No figure of §6 changed |
| 1.0 | 24 Dec 2026 | as released with EmissionGate 0.3.0, which did not name it |
