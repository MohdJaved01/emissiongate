# What the figures are, and what you may say with them

For sustainability, communication and legal teams. As of 28 December 2026. Not legal advice.

## The statement of method

> EmissionGate **estimates** the greenhouse gas emissions of making the electricity that cloud resources use in a year. It multiplies the size, the hours and the load of a resource with energy coefficients and
> yearly grid averages published by Cloud Carbon Footprint, location-based. Ranges also use grid averages by Ember and, for the US, by EPA, and suggestions to move work to other hours use half-hourly values of Great Britain's grid operator. The load of a new resource
> is assumed and shown as a range. Network traffic, managed storage, the making of the hardware and the supply of fuel are not included. It is not a measurement, and nobody outside the project has reviewed the method yet.

In full: [METHODOLOGY.md](../METHODOLOGY.md). Every result of the gate and every run report names the version of the method and the source of its factors. If you quote a figure, quote these with it, and the range if there is one.

## In your sustainability report

Use it as **supporting evidence** for how you steer decisions. Do not use it as the figure of your footprint.

| | Cloud emissions in your inventory | EmissionGate |
|---|---|---|
| Source | your provider's own figures | an estimate from outside |
| Question | how much was it, for all of it? | what does this change do? |
| Scope for you | GHG Protocol Scope 3, category 1 (purchased goods and services) | a part of that: electricity only |
| Assurance | your auditor can ask the provider | none |

- **GHG Protocol.** Do not add our figures to an inventory that has the provider's: the same electricity would be counted twice. The difference between them can be shown: `emissiongate reconcile` puts them side by side.
- **ESRS E1.** The standards of 2026 (Delegated Regulation (EU) 2026/1563, for financial years from 1 January 2027; companies may use them for 2026) ask for gross Scope 1, 2 and 3 emissions in E1-8 and for actions
  in E1-5. Scope 3 may be estimated, but the undertaking has to choose and explain the method. Our figures can illustrate an *action*, such as "changes to infrastructure are checked for emissions before they are merged". They
  are not an assured disclosure, and an E1-8 total should not rest on them.
- **Avoided emissions** are not a reduction in your inventory. Report proposed and merged changes separately, and never call something saved that was not merged and deployed. `emissiongate calibrate` compares a prediction with what came of it.

## In advertising and public statements

| You may say, if it is true | Do not say |
|---|---|
| "We check the estimated emissions of infrastructure changes before we merge them." | "Our cloud is green", "carbon-neutral", "climate-friendly" |
| "The changes that we merged in 2026 are estimated to use X kgCO2e a year less electricity-related emissions than the configurations they replaced. Method: …" | "We saved X tonnes", without *estimated*, the period, what it is compared with and the method |
| "The estimate is a range of X to Y, because the load is assumed." | the middle of a range as if it were known |

The rules behind this:

- **UK:** the CMA's [Green Claims Code](https://www.gov.uk/government/publications/green-claims-code-making-environmental-claims). Claims must be truthful and accurate, clear and unambiguous, not hide important
  information, compare fairly, consider the full life cycle, and be substantiated. Since 6 April 2025 the CMA can fine a business itself, under the Digital Markets, Competition and Consumers Act 2024.
- **US:** the FTC's [Green Guides](https://www.ecfr.gov/current/title-16/chapter-I/subchapter-B/part-260) (16 CFR Part 260), last changed in 2012: no general claims without a limit to specific benefits (§ 260.4),
  and clear comparisons (§ 260.2(d) and the examples there).
- **EU:** Directive (EU) 2024/825, applied since 27 September 2026, for businesses towards consumers. It forbids general claims such as "green" without recognised excellent performance, and claims that a product is neutral or
  reduced in emissions because of offsets. The separate Green Claims Directive was never adopted; the Commission has said that it will withdraw it.

## What we say about EmissionGate

**We make no environmental claim about EmissionGate itself.** We do not say that it is green or that it saves more than it uses. It reports an estimate of the energy of its own run, as information. The "payback
ratio" in a run's report divides a year of *proposed* savings by the electricity of *one* run. It is there to notice a run that costs too much, leaves out most of what the program needs over its life, and must not be used in advertising.

The published examples use made-up infrastructure. They show how the calculation works, not what anybody saved.
