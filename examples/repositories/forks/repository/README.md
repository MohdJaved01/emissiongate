# Pull requests from forks

An example for [EmissionGate](https://github.com/MohdJaved01/emissiongate), which says what an infrastructure change does to electricity use and emissions, in the pull request. **Everything here is made up**, and nothing is ever applied.

A repository that strangers contribute to. Their code must never run beside a credential.

| File | What it is |
|---|---|
| `main.tf` | two web servers, made up |
| `.github/workflows/emissiongate-gate.yml` | two jobs, and one of them runs. A branch of this repository is planned by a job that may have your role. A fork is planned by the gate, without network and without credentials |
| `.github/workflows/emissiongate-publish.yml` | the same for both: it reads the result as data that a stranger made |

If your code needs no credentials to plan, the [smallest setup](https://github.com/MohdJaved01/emissiongate-example-minimal) already works for forks, with one job.

- **Never use `pull_request_target`** for this. It gives a stranger's code your token.
- GitHub asks a maintainer before it runs workflows for somebody's first pull request. Keep that on.
- A fork's code may need remote modules or data sources. Then it is "not evaluated", and a maintainer decides.

## See it

**[Pull request 1](../../pull/1)** is from a branch of this repository, so it shows the first job. **The job for forks has not been tried on a real fork yet.** To try it: fork this repository, change a number in `main.tf` and open a pull request.

## Use it

*Use this template*, or copy the files. Then

1. change `data-origin: synthetic` to `customer` in both workflows, or the comment calls your figures synthetic;
2. replace the code with yours;
3. open a pull request that changes it. The workflows have to be on the default branch first.

Before version 1.0, do not make the check a required one on real infrastructure. [Documentation](https://mohdjaved01.github.io/emissiongate/) · [Other examples](https://github.com/MohdJaved01/emissiongate/blob/main/docs/EXAMPLES.md)

This repository is made from [`examples/repositories/forks`](https://github.com/MohdJaved01/emissiongate/tree/main/examples/repositories/forks). Please report problems there. Apache-2.0.
