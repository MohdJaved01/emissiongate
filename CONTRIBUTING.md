# Contributing

Thank you for helping. This page says what to do before a pull request, and what you confirm with it.

| You want to | Go to |
|---|---|
| report a vulnerability | [SECURITY.md](SECURITY.md), never a public issue |
| ask something, or report a bug | [SUPPORT.md](SUPPORT.md) |
| change something small | open a pull request |
| change what it does, or add something larger | open an issue first, so that you do not write code that cannot be merged |

By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).

## Never in an issue or a pull request

Everything here is public. No real plans, account ids, resource names, prices, telemetry or customer names, and no
tokens. Make an example with made-up names: a few lines of HCL are usually enough.

## What cannot be merged

The rules in [AGENTS.md](AGENTS.md#non-negotiable-invariants) hold for every change. Most often it is one of these:

- a coefficient, a grid intensity or a price without a published source (invariant 5);
- code that changes infrastructure, or could (invariant 3);
- a network call in a test, or in anything that has to work offline (invariant 10);
- a figure from a language model (invariant 1).

A change to one of these rules, to the methodology or to a recorded decision needs a new [ADR](docs/adr/README.md).

## Make the change

Set up as in [The sweep](docs/SWEEP.md#setup). Then:

```bash
make lint test agent-check    # what CI runs first; no network
git commit --signoff
```

A change to a figure needs a test with numbers that can be checked by hand. A change that users notice needs a line in [CHANGELOG.md](CHANGELOG.md).
Pull requests are merged with a merge commit, so write commit messages that say why.

## Sign off your commits

`git commit --signoff` adds a line with your name and the address of your commits:

```
Signed-off-by: Your Name <you@example.org>
```

With it you certify the [Developer Certificate of Origin](https://developercertificate.org), version 1.1:

> By making a contribution to this project, I certify that:
>
> (a) The contribution was created in whole or in part by me and I have the right to submit it under the open source
> license indicated in the file; or
>
> (b) The contribution is based upon previous work that, to the best of my knowledge, is covered under an appropriate
> open source license and I have the right under that license to submit that work with modifications, whether created in
> whole or in part by me, under the same open source license (unless I am permitted to submit under a different
> license), as indicated in the file; or
>
> (c) The contribution was provided directly to me by some other person who certified (a), (b) or (c) and I have not
> modified it.
>
> (d) I understand and agree that this project and the contribution are public and that a record of the contribution
> (including all personal information I submit with it, including my sign-off) is maintained indefinitely and may be
> redistributed consistent with this project or the open source license(s) involved.

- The check `sign-off` fails if one is missing. To add it to all commits of your branch: `git rebase --signoff main`. Rebase, too, when `main` has moved on:
  a merge commit needs a sign-off like any other.
- If you do not want to show your address, use the one GitHub gives you (*Settings → Emails*) for your commits and the sign-off.
- If you write this at work, your employer may own it. Ask before you sign.
- You keep your copyright. Your contribution is under the [Apache License 2.0](LICENSE), as its section 5 says. There is no contributor licence agreement.

## If an AI tool helped

That is fine, and most of this repository was written that way. You are the author of what you hand in:

- read and understand all of it, and check that it copies nobody's code;
- sign it off yourself. **A tool must not add a sign-off**, because only a person can certify something;
- name the tool in the commit message, for example `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
