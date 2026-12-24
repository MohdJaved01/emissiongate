# Corpus: plans of public modules

Real module code is written in ways the synthetic estate is not. This corpus measures how much of it the gate
can put a figure on (ADR-0021's target, ADR-0037).

| File | What it is |
|---|---|
| `sources.json` | 18 repositories at pinned commits, and the OpenTofu versions. All are Apache-2.0 |
| `build.py` | plans every example of every repository, without an AWS account |
| `plans/*.json.gz` | the plans, shortened by `build.keep` |
| `plans/manifest-*.json` | for each example: its commit, the module versions, and the file or the error |
| `plans/gaps.json` | every resource that has no figure but should have one, with the reason |
| `test_corpus.py` | the coverage, the known gaps, and that three OpenTofu versions read the same |

**The rules.** Every example of a chosen repository is in, whether or not the gate can read it. An example that does
not plan offline stays in the manifest with its error, and is not in the share. The share counts resources, not
examples.

**What the plans are not.** They are examples, not a customer's infrastructure. Every resource in them is new.
Data sources return made-up values, the account number is `123456789012`, the placeholder in AWS's documentation, and
the ids of resources that some examples name are zeros.

What a resource cannot have a figure for is not in `gaps.json`: Lambda and S3, whose energy follows their use, ECS tasks
on instances that are counted themselves, and an Aurora cluster, whose members are resources of their own.

## Make them again

It runs other people's code and needs the network, so it runs on GitHub: change `sources.json` or `build.py` in a pull
request, or start the `corpus` workflow. Then download the three artefacts into `plans/`, look at what changed, and
commit it. `python tests/corpus/test_corpus.py` writes `gaps.json`.

## Licence

The plans are made from the modules in `sources.json` and the modules those call, listed in the manifests. They are
Copyright their authors (terraform-aws-modules: Anton Babenko and contributors; Cloud Posse, LLC) and under the
Apache License 2.0, which is in `LICENSE-apache-2.0`. Changed: they are OpenTofu's output for the examples, shortened.
