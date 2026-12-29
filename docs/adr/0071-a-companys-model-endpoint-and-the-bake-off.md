# ADR-0071: A company's own model endpoint, and a bake-off to choose the model

- Status: accepted (2026-12-29, by the maintainer)
- Date: 2026-12-29
- Builds on ADR-0013 (the runtime model and the rule to choose it) and ADR-0051 (what the model may see, and who allows it)
- Changes no invariant

## Context

The sweep can ask a model, and only through Ollama. Many companies do not run models on laptops: they have one endpoint for all, usually with the OpenAI-compatible API. The settings for it exist since the first version, and no code. The comparison of models in
ADR-0013 was never built either, so `gpt-oss:20b` is the default without evidence.

## Decision

**The endpoint**

- **`EG_LLM_PROVIDER=openai_compat`** sends the same prompts to `EG_OPENAI_COMPAT_URL`. Everything around the call stays: allowed options, schema, one second try, the rules when it fails, the ledger, the budget.
- **Off until the policy allows both** the provider (`llm.providers`) and the host (`llm.hosts`). The default allows neither.
- **The key and the address come only from the environment**, `EG_OPENAI_COMPAT_KEY` and `EG_OPENAI_COMPAT_URL`. If the key is in a `.env` file, the program stops. An address there is ignored: the file may come with somebody's code, and would say where the key goes. It is sent only by https or to this machine, and no redirect is followed. No setting, error, report or ledger has it.
- **For a customer's code no `.env` and no policy.yaml of the current directory is read at all**, by the sweep and the bake-off. Such a file could also name the program that runs as OpenTofu. The policy of the repository's default branch has a say as well: if it does not allow the model, none is asked.
- **An answer without token counts is not used**, because the ledger and the budget need them.
- **Its energy is not measured, and the report says so.** The run's own footprint is then marked as incomplete, and there is no payback ratio, which would look too good. The same now holds for an Ollama server on another machine.

**The bake-off**

- **`emissiongate bakeoff`** asks each model the twelve questions in `fixtures/llm_cases/`, with the prompts of a real run: six choices, three repairs, three texts. Everything in them is made up. A person runs it, because it needs a model.
- **It covers only calls that exist.** The plan for M1.5 also had two classifications and a trap. The sweep asks no model for either: rules decide them.
- **The rule of ADR-0013 stays, and code applies it**: at least 95% valid answers at once and 90% right ones, then the least energy per case. With twelve questions, 95% means all of them.
- **If the energy of a model that qualifies is not known**, as with a hosted one, the rule does not choose. A person does. A figure that is estimated, and not measured, is enough for the comparison; the table says which it is.
- **Each model has the limits of the policy.** If one of them cannot finish, the others' results are kept and nothing is chosen.

## Consequences

- Until somebody has run the bake-off, the default model is still a choice without evidence.
- An endpoint has to enforce or at least follow a JSON schema. If it does not, the answers are thrown away and the rules decide.
- `--mode local` means "with the model", also if that is not local.
- We name no hosted model and test none. AGENTS.md asks for an open-weight one, and the licence of any other is for the customer to check.

## Alternatives

- **The SDKs of the providers.** Each is a dependency with its own network code. This API is one request.
- **Estimate the energy of a hosted model from its tokens.** There is no published factor that we could cite.
