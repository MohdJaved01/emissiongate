# ADR-0054: Names in evidence, and how long it is kept

- Status: accepted (2026-12-26, by the maintainer, in advance for E6)
- Date: 2026-12-26
- Builds on ADR-0018, ADR-0048, ADR-0049 and ADR-0052
- Changes no invariant

## Context

An audit needs to know who accepted an increase, and why. A login and a free-text reason are personal data. Storage that nobody can delete from is what an audit
wants, and is where a request for erasure cannot be met.

## Decision

- **We write down which personal data there is** ([EVIDENCE.md](../EVIDENCE.md#personal-data)): logins of people who accepted or tried to, their reasons, and the owners and
  reasons of suppressions. The customer decides how long to keep them; the Action has `retention-days`.
- **`emissiongate evidence pseudonymise` makes a copy without names.** Each person becomes a pseudonym made with a key that the customer keeps (HMAC-SHA-256), so the same person
  is the same pseudonym in every run. Reasons are removed, and so are the platform's error messages, which can quote a login. The comment is left out: it is on the pull request.
- **The copy is evidence of its own**: it has a new chain, can be verified and replayed, and names the hash of the original it was made from.
- **It fails closed.** A run that was changed is not copied, a key shorter than 32 characters is refused, and if any known name is left as a word in any other field, nothing is written.
- **The evaluate run cannot stop the copy.** It comes from the pull request's side. If it cannot be copied without names, the copy is made without it and says so.
- **The example stores the copy** when the key is set, not the original.

## Consequences

- **Pseudonymous is not anonymous.** Who has the key can work out a person from a list of logins, and the pull request's number leads to the page on GitHub that shows who
  accepted. Destroying the key ends the first, not the second.
- The repository's name, the pull request's number and the commit stay, because without them the evidence is about nothing.
- The names of resources, projects, teams, environments, rules and tag values, file paths and the image's address stay as they are, also if one is a person's name: nothing says that it is.
- Because it fails closed, a login that is an ordinary word can stop a copy when a sentence uses that word. The message says where.

## Alternatives

- **Pseudonyms in the original.** The comment and the check must say who accepted, and the approval rules need the login.
- **A plain hash of the login.** Anyone can hash a list of logins and compare.
