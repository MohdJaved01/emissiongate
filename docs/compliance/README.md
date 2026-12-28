# Compliance and procurement pack

For the security, privacy, legal and procurement teams of an organisation that wants to run EmissionGate.

> **Draft, 28 December 2026. No lawyer has reviewed it, and nothing here is legal advice.** The maintainer wrote it with an AI tool's help, from the code
> and from the laws' own texts. What we still have to ask a lawyer is in [LEGAL_QUESTIONS.md](LEGAL_QUESTIONS.md).

| Your question | Page |
|---|---|
| How does it work, what does it reach, what can go wrong? | [SECURITY_OVERVIEW.md](SECURITY_OVERVIEW.md) |
| Which personal data does it handle, and who gets it? | [PRIVACY.md](PRIVACY.md), with a [template for your DPIA](DPIA_TEMPLATE.md) |
| What happens when somebody finds a vulnerability? | [VULNERABILITY_MANAGEMENT.md](VULNERABILITY_MANAGEMENT.md) |
| How is it developed? | [SSDF.md](SSDF.md): a self-assessment against NIST SP 800-218 |
| Short answers for your own questionnaire | [QUESTIONNAIRE.md](QUESTIONNAIRE.md) |
| Does the EU Cyber Resilience Act apply? | [CYBER_RESILIENCE_ACT.md](CYBER_RESILIENCE_ACT.md) |
| What may we say with the figures? | [CARBON_CLAIMS.md](CARBON_CLAIMS.md) |
| Which AI is in it? | [AI_GOVERNANCE.md](AI_GOVERNANCE.md) |
| What is in the package and the image? | [THIRD_PARTY.md](../../THIRD_PARTY.md), [NOTICE](../../NOTICE), and the [SBOM of each release](SECURITY_OVERVIEW.md#check-what-you-run) |

## What you should know first

- **You run it, not we.** EmissionGate is a program in your CI. There is no service, no account and no server of ours, and we get no data from you.
- **So there is no SOC 2 or ISO 27001 report.** Those are about an organisation that runs a service. If there is ever a hosted version, it will need one.
- **It is free software from one person**, under Apache-2.0: no contract, no warranty (sections 7 and 8 of the licence) and no paid support.
  [GOVERNANCE.md](../../GOVERNANCE.md) says what that means for you.
- **It is not finished.** Until version 1.0 we advise against using it as a required check on real infrastructure ([SECURITY.md](../../SECURITY.md)). Nobody outside the project has
  tested its security or reviewed its method yet.
