# ADR-0051: What the sweep's model may see, and where it may run

- Status: accepted (2026-12-26, by the maintainer)
- Date: 2026-12-26
- Builds on ADR-0004, ADR-0012 and THREAT_MODEL. The gate still uses no model
- Changes no invariant

## Context

A prompt had every tag of a resource and the last lines of OpenTofu's error, which can quote the code. Whoever writes a tag or a comment could write
to the model. The model can only choose among allowed values, but it could be talked into one, and its prose goes into a pull request. Prompts went to any
address in `EG_OLLAMA_URL`, and through a proxy if the environment had one.

## Decision

- **A prompt has no free text from a repository.** Three known tags, each only with a known value; a resource name only in a plain form, or else no model is
  asked; of an error, only the summaries that OpenTofu itself has. A test lists every variable a prompt may use.
- **What the model writes is made inert** (no markup, links or mentions) and labelled as written by a language model. The numeric-claim filter stays.
- **The policy says who may be asked.** `llm.providers` (`ollama`, the only one that is built) and `llm.hosts` (this machine). Proxies of the environment
  are ignored.
- **`EG_LLM_PROVIDER=none` switches the model off.** So does `llm: {providers: []}`, for everyone who uses the policy.

## Not in this decision

- **An enterprise endpoint.** The plan calls the OpenAI-compatible path existing, but it was never built. It comes with the sweep on real data (E11), as one more
  provider in the list.
- **Opt-in per repository, a rate limit, quiet hours and a kill switch for the sweep's pull requests.** The sweep opens none yet. A key that limits nothing
  would promise something, so these come with live pull requests (E11).

## Consequences

- Repairs of a failed plan know less about the error. The model still sees which values were tried and which are left.
