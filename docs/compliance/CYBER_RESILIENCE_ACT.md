# The EU Cyber Resilience Act

Regulation (EU) 2024/2847 sets security duties for software sold or supplied in the EU. This is our reading of it on 28 December 2026, not legal advice, and
[a lawyer has to confirm it](LEGAL_QUESTIONS.md).

## The project today: outside it, as we read it

The Act covers software that is *made available on the market*: supplied "in the course of a commercial activity" (Article 3). For free and open-source software that depends on whether
its publisher makes money with it (recital 18). The Commission's [guidance](http://data.europa.eu/eli/C/2026/6013/oj) (C/2026/6013) says:

| Role | Who | EmissionGate |
|---|---|---|
| Manufacturer | whoever places a product on the market under their name | no: nobody pays for it or for access to it, and it opens no paid service |
| Open-source software steward (Article 24) | a *legal person*, not a manufacturer, that supports such software in the long run | no: the maintainer is a natural person |
| Contributor | whoever gives code to a project that others are responsible for | not covered |

A free version that a natural person supplies "is not within the scope of the CRA" (paragraph 53). Offering advice for money beside a tool that everyone can download does not change that (paragraphs 55 and 56, example 18). Neither do donations, as long
as nothing depends on them (paragraphs 61 and 62).

## What would change it

| If | then | from |
|---|---|---|
| somebody sells it, sells access to updates or fixes, or offers a paid edition | they are the manufacturer of that version: risk assessment, technical documentation, conformity assessment and CE marking, security updates for the support period | 11 December 2027 |
| | and they report actively exploited vulnerabilities and severe incidents within 24 hours, then 72 hours, then a final report (Article 14) | since 11 September 2026 |
| a company or a foundation takes the project over and gives it away | it may be a steward: a documented security policy, working with the authorities, some reporting; no administrative fines (Article 64(10)) | 11 December 2027 |

The EU's authorities would ask for much that already exists: a [vulnerability policy](VULNERABILITY_MANAGEMENT.md), an SBOM, signed releases, a [threat model](../THREAT_MODEL.md).

## If you put EmissionGate into a product of your own

Then you are the manufacturer of your product, and Article 13(5) asks you for due diligence with components, also free ones. The [security overview](SECURITY_OVERVIEW.md), the
[SSDF assessment](SSDF.md) and the SBOM are meant to help. If you find a vulnerability in it, Article 13(6) asks you to [tell us](../../SECURITY.md), and to share your fix.

If you only use it in your own CI, you place nothing on the market with it.

## Sources

[Regulation (EU) 2024/2847](http://data.europa.eu/eli/reg/2024/2847/oj): Articles 3(13), 3(14), 3(22), 3(48), 13, 14, 24, 64(10) and 71, recitals 15, 18 and 19 ·
[Commission guidance C/2026/6013](http://data.europa.eu/eli/C/2026/6013/oj), section 3 · [the Commission's page on open source](https://digital-strategy.ec.europa.eu/en/policies/cra-open-source)
