# AI in EmissionGate

As of version 0.10.1 and 31 December 2026. Not legal advice.

## Short version

- **The gate has no AI in it.** It calculates with fixed rules. That is the part which checks pull requests.
- **The sweep can ask a language model**, if you want: to choose between options that fixed rules allow, and to write a paragraph of explanation. It runs on your machine, or at an endpoint of your company if you set that up. Without a model the sweep works with rules alone.
- **No figure for emissions, energy, cost or savings comes from a model**, and no model can change infrastructure, open, merge or approve anything.
- **AI tools wrote nearly all of the code.** A person approved it.

## Models

| Model | Used for | Where it runs | Licence | Origin |
|---|---|---|---|---|
| `gpt-oss:20b` | choices and prose in the sweep; default | your machine, with Ollama | Apache-2.0, with OpenAI's [usage policy](https://github.com/openai/gpt-oss/blob/main/USAGE_POLICY), which asks for compliance with the law | OpenAI |
| `qwen3.5:9b`, `qwen3.6:27b-coding` | nothing yet: named for a comparison of models that nobody has run | the same | Apache-2.0 | Alibaba Cloud |

If you use [an endpoint of your company](../SWEEP.md#with-a-model), you choose the model, and its licence and its operator's terms are for you to check.

We ship no model and train none. You download it with Ollama. Nothing you do trains one.

| | |
|---|---|
| What it sees | types, regions and average load of resources, plain names, a few known tag values, the options it may choose from. No code, no free text ([ADR-0051](../adr/0051-what-the-sweeps-model-may-see.md)) |
| What it returns | one of the allowed options, or a text. Anything else is thrown away, and the rule decides |
| Text with a figure for emissions, energy, cost or a percentage | is thrown away and replaced by a template. Other numbers can remain, so read them as you read the rest of the text |
| Known weaknesses | it can give poor reasons that sound good. So its text is labelled, and the decision rests on the figures and the plan |
| Records | every call: model, tokens, time and result, in the ledger |
| To switch it off | `EG_LLM_PROVIDER=none`, or `llm: {providers: []}` in the policy, for everyone |

## People decide

1. A person starts a sweep and approves what it may look at.
2. Everything it proposes is a draft of a pull request. A person reads it, and merges it or not.
3. If the gate stops an increase, only a person with write access can accept it, with a reason. A bot cannot. On Azure DevOps and Bitbucket it must be an account that your policy names, so name only people.
4. Nothing is applied. There is no code for it.

More: [AGENT_DESIGN.md](../AGENT_DESIGN.md#7-human-oversight).

## EU AI Act

Regulation (EU) 2024/1689, as changed by Regulation (EU) 2026/1744. Our reading, for [a lawyer to confirm](LEGAL_QUESTIONS.md):

| Question | Gate | Sweep with a model |
|---|---|---|
| An AI system (Article 3(1))? | no: rules defined only by people (recital 12) | yes, we assume so |
| Forbidden (Article 5)? | no | no |
| High-risk (Article 6, Annexes I and III)? | no | no. It is a tool for developers and decides nothing about people. Annex III names safety components of critical digital infrastructure; it proposes drafts of cost and carbon changes and is not meant to be one |
| Free software exempt (Article 2(12))? | – | yes, except for the duties of Article 50 |
| People talk with it (Article 50(1))? | no | no, it is not a chat |
| It writes text (Article 50(2), since 2 August 2026)? | no: the comment is a template | yes. Its text is labelled for readers ("written by a language model"), and for programs since 0.6.2 by the comments `ai-generated:start` and `ai-generated:end` around it |

If you use the sweep with a model, you are a *deployer*. Article 4 then asks you to support the AI literacy of the people who use it: this page and [AGENT_DESIGN.md](../AGENT_DESIGN.md) can be part of that. The label of text on
matters of public interest (Article 50(4)) should not matter for a pull request.

## If you use ISO/IEC 42001 or the NIST AI RMF

What we have that fits your management system. We are certified for nothing.

| NIST AI RMF 1.0 | ISO/IEC 42001, Annex A | What there is |
|---|---|---|
| Govern | A.2 policies, A.3 internal organisation | [the rules](../../AGENTS.md#non-negotiable-invariants) for what a model may do; [who is responsible](../../GOVERNANCE.md) |
| Map | A.4 resources, A.5 assessing impacts | this page; [threats through the model](../THREAT_MODEL.md) (B6). An impact assessment is yours to make |
| Measure | A.6 life cycle, A.7 data | [tests with canned answers](../../tests/security/test_prompt_injection.py), a run against known answers (`make score`). A comparison of models (`emissiongate bakeoff`) is built, but nobody has run it |
| Manage | A.6.2.8 event logs, A.8 information for interested parties, A.9 use of AI systems | the ledger; labels; the switch; fixed limits for calls, tokens and time |
| – | A.10 third parties | the table of models above; [THIRD_PARTY.md](../../THIRD_PARTY.md) |

## AI tools in development

Claude Code wrote the code, the tests and these pages, following [AGENTS.md](../../AGENTS.md). What limits the risk: required checks, tests that were seen to fail first, figures that can be checked by hand, and a maintainer who
approves. What is missing: a second person who reads the code. Contributors may use such tools too, but [only a person can sign off](../../CONTRIBUTING.md#if-an-ai-tool-helped).
