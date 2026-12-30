# Questions for a lawyer

What the maintainer could not settle without one. Each has our present assumption, which the other pages follow. Nobody has answered them yet; when somebody does, the answer and its date go here.

| # | Question | We assume |
|---|---|---|
| 1 | **Cyber Resilience Act.** Is a natural person who gives the software away outside it? Would paid advice by the maintainer, or their employer's use of the project, change that? | outside; see [our reading](CYBER_RESILIENCE_ACT.md) |
| 2 | **AI Act.** Is publishing the sweep on GitHub "placing on the market" by a provider? Are the labels enough for Article 50(2)? | labels are given in any case; see [our reading](AI_GOVERNANCE.md#eu-ai-act) |
| 3 | **Rights in the code.** AI tools wrote nearly all of it. In which countries is there a copyright that Apache-2.0 can license, and does it matter for users if there is not? Has the maintainer's employer any claim? | the maintainer owns what can be owned, as they confirmed on 19 November 2026 |
| 4 | **LGPL-2.1.** Is it enough that `pycountry` is installed unchanged as a package of its own? In the image too? | yes ([ADR-0056](../adr/0056-licences-of-what-we-ship.md)) |
| 5 | **GPL and MPL in the image.** Is a second image with the source code, beside each image, enough? For how long must it stay? | yes, for as long as the image can be downloaded |
| 6 | **Factors.** Cloud Carbon Footprint's data are under Apache-2.0, Ember's and the UK's under CC BY 4.0. Four values of the US EPA are from a repository under the MIT licence. Is the attribution in [NOTICE](../../NOTICE) and in the comment enough, also for the EU's database right? | yes |
| 7 | **Privacy.** Is the project really neither controller nor processor for what users run themselves? Does the public record of contributors need a notice under Article 13 GDPR? | neither; [PRIVACY.md](PRIVACY.md) is the notice |
| 8 | **Liability.** Do sections 7 and 8 of Apache-2.0 hold for a gift under the law of the maintainer's country, and for users in the EU after the new Product Liability Directive (EU) 2024/2853? | it exempts free software outside a commercial activity (Article 2(2)) |
| 9 | **The name as a claim.** Directive (EU) 2024/825 counts product names among environmental claims. Can "EmissionGate" be one, if a company ever sells it to consumers? | no: it names a check, not a benefit, and it is not for consumers |
| 10 | **The name as a mark.** See below | – |
| 11 | **Export control.** Does publishing it, with OpenTofu and Python's TLS inside the image, need a notification anywhere? | no: public open-source software with standard encryption |

## The name "EmissionGate"

**This was a look around, not a trademark search.** On 28 December 2026 the maintainer's AI tool found nobody else who uses the name:

| Where | Result |
|---|---|
| web search for "EmissionGate" and "Emission Gate" | only this project |
| GitHub, PyPI, npm | no other project, package or account of that name (one unrelated repository mentions the word) |
| domains `emissiongate.com`, `.io`, `.dev`, `.org` | not registered |
| **registers of trademarks (WIPO, EUIPO, UKIPO, USPTO, India)** | **not searched** |

To do before the name is used for anything commercial: a search for identical and similar marks in classes 9 (software) and 42 (software as a service, environmental consulting), in the countries that matter, by somebody who
does this for a living. The word also describes what the tool does, which can make it hard to protect. And "-gate" sounds like a scandal, "Dieselgate" above all: that is not a legal problem, but it is one to think about.
