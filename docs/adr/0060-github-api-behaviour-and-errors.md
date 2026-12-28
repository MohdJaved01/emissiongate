# ADR-0060: How the gate behaves when GitHub does not, and what its errors are called

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E9 in advance)
- Date: 2026-12-28
- Builds on ADR-0021 (exit codes), ADR-0022 (a refusal is never a verdict) and ADR-0032 (the platform)
- Changes no invariant

## Context

The publish step asks GitHub about ten things and writes two. Until now it repeated a request twice after a server error, and nothing else:

- A rate limit was an error at once, although GitHub says when to come back.
- A new comment whose answer got lost was sent again, so there could be two. The same held for the check.
- If the check could not be written, the job was green all the same. The commit could show an older check that had passed.
- An outage while the pull request was read looked the same as a newer push: exit code 0, nothing published.
- Why something was not evaluated was a sentence. No program could count or route it.

GitHub [documents](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api) what it expects of a client.

## Decision

- **Limits.** For 403 and 429: wait as long as `retry-after` says, else until `x-ratelimit-reset` if nothing remains, else a minute if the answer speaks of a limit. Any other 403 is a refusal
  and is not repeated.
- **Repeats.** Up to four tries. The pause doubles, with some chance added. All waiting of a run together is at most 240 seconds; a longer wait is an error at once.
- **A POST without an answer is not simply repeated.** The comment is looked for by its marker. The check gets a name of its own for each run (`external_id`, with a random part), and is looked for by that.
- **An answer that is not what GitHub documents is an error** of the same kind as no answer, not a crash. Redirects are followed for reads, at most three, on the same host only.
- **What was read is kept with its `ETag`** for the length of a run, and asked for again with it: an unchanged answer does not count against the limit.
- **Exit code 2 when the result did not reach the pull request**, whatever the result is. An outage while the pull request is read is 2 as well, and not "stale".
- **Exit codes** mean the same everywhere: 0, 1 for "the answer is no", 2 for "it did not run to the end". An unforeseen error is 2, with its traceback but without the values of variables.
  Commands that used 1 for an error before keep it.
- **A code for every reason** (`reason_code`): two closed lists in `contracts.py`, one for what was not evaluated and one for runs without a result. They are part of the compatibility contract
  of ADR-0021. New ones may be added in a minor version.

## Consequences

- A required check that could not be set stays as it was. The red publish job and its page are what shows it.
- `gate_result.json` and `evidence.json` have a new field. Those of 0.6 are still read, and replayed exactly.
- The publish job can take four minutes longer than before, where it used to fail.
- One more request after a write without an answer. The usage of each run is in the ledger, as `github.usage`.

## Alternatives

- **A library for retries.** It would not know which write may be repeated. That is the hard part, and it is 60 lines.
- **Keep answers between runs,** to save more requests. Then the publish step would read a cache that others may have written.
- **Exit code 3 for the platform.** A program can tell by the reason; more codes would break what ADR-0021 froze.
