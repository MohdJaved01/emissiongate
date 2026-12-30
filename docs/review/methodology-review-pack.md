# Methodology review: a pack for the reviewer

For a carbon-accounting practitioner who has not seen this project. It takes about two hours. You need no access to any system.
All that you need is in this repository, and nothing in it is from a customer.

Status: **not reviewed yet.** The result will be published here, with the reviewer's name if they agree, and with every finding.

## What the tool does

EmissionGate reads a change to infrastructure code before it is made and says how much the yearly emissions would change. A person
decides what to do with that. It covers AWS compute, databases and volumes.

It is an estimate from public coefficients. It is not a measurement, and it is not made for a greenhouse-gas inventory.

## What to read

1. [METHODOLOGY.md](../METHODOLOGY.md), §0 to §4: scope, formulas, ranges and comparison with AWS. This is version 1.1 of the methodology.
2. One example of a comment: [USING_THE_GATE.md](../USING_THE_GATE.md).
3. If you want to check a calculation: §6 has worked examples with all their inputs.

## Questions we cannot answer ourselves

Please answer each with *acceptable*, *acceptable if…* or *not acceptable*, and why.

**Scope and wording**

1. Is "location-based, operational emissions of cloud usage, for the customer's Scope 3 category 1" the right description of these figures?
2. Each comment says that embodied emissions and networking are not included. Is it enough to say so, or does leaving out embodied emissions
   mislead when a change replaces a machine with a newer one?
3. Is "kgCO2e per year" fair for a change that may last only some months?

**Grid factors**

4. Some values look wrong. Cloud Carbon Footprint gives Zurich (`eu-central-2`) Germany's value, 368 g/kWh, and London (`eu-west-2`)
   Ireland's, 305. Ember has 39 for Switzerland and 218 for the United Kingdom. We publish CCF's and show the other in the range. Calgary
   (`ca-west-1`) has Canada's average in both sources. Should we correct any of them?
5. CCF's values are old in places. Ember's are from 2025 (2024 for Hong Kong and Bahrain), but count the whole life cycle of each source and a whole country.
   Should we change to Ember, stay with CCF, or use something else? The table is in §3c. In the US both values are of EPA's eGRID2023: CCF's for the
   large NERC region, the other for the smaller subregion. That is 365 or 270 g/kWh for N. Virginia, and 299 or 195 for N. California. Which area should a figure use? And is
   SERC Virginia/Carolina the right subregion for N. Virginia, whose utilities are in the PJM market? For `us-gov-east-1` CCF's code has the value of
   SERC, and its documentation that of RFC.
6. Is it right to show the distance between the two as the uncertainty of the grid factor? They differ in method, or in the US in area, and not only in quality.

**Energy**

7. A new resource is assumed to run at 50% CPU, which is CCF's average, with a range from 10% to 90%. Is there a better published value?
8. Power is a straight line between idle and full load. Is that good enough for a *change* between two machines?
9. For a processor that CCF does not rate we use the constant that CCF calls its average: 2.12 W per vCPU at half load. The 20 rated ones in our
   file have a mean of 2.41 W, and the highest is a new one, AMD EPYC of the 5th generation. Should we refuse to give a figure instead?
10. One PUE, 1.135, is used for every AWS region. AWS's fact sheets have others for 2025: [1.09 in
    Stockholm](https://sustainability.aboutamazon.com/aws-sustainability-fact-sheets/aws-fact-sheet-sweden.pdf), [1.19 in
    Canada](https://sustainability.aboutamazon.com/aws-sustainability-fact-sheets/aws-fact-sheet-canada.pdf) and [1.25 in
    Seoul](https://sustainability.aboutamazon.com/aws-sustainability-fact-sheets/aws-fact-sheet-south-korea.pdf). Should we use them?

**Use**

11. A pull request needs a person's acknowledgement above a threshold in kgCO2e a year. Is a decision like that a fair use of figures
    with this uncertainty?
12. What must a company **not** do with these figures? We want to print your answer.

## How to give the result

Open an issue in the repository, or send the maintainer a document. For each finding: the question or section, how serious it is
(*wrong*, *misleading*, *could be better*), and what would fix it.

What happens then: each finding gets an answer in this file. One that changes a formula, a factor or a default gets a new version of the
methodology and an ADR, and the worked examples are calculated again.
