# The smallest setup

An example for [EmissionGate](https://github.com/MohdJaved01/emissiongate), which says what an infrastructure change does to electricity use and emissions, in the pull request. **Everything here is made up**, and nothing is ever applied.

One directory of OpenTofu code, and two workflow files. This is what the [quickstart](https://github.com/MohdJaved01/emissiongate/blob/main/docs/QUICKSTART.md) makes.

| File | What it is |
|---|---|
| `main.tf` | two web servers, made up |
| `.github/workflows/emissiongate-gate.yml` | plans the change and computes. No token, no network |
| `.github/workflows/emissiongate-publish.yml` | writes the comment and the check. Never sees the code |

## See it

**[Pull request 1](../../pull/1)** has six servers instead of two. The gate says what that means for a year, and suggests to turn them off at night, because they are tagged `dev`, or to take ARM processors.

## Use it

*Use this template*, or copy the files. Then

1. change `data-origin: synthetic` to `customer` in both workflows, or the comment calls your figures synthetic;
2. replace the code with yours;
3. open a pull request that changes it. The workflows have to be on the default branch first.

Before version 1.0, do not make the check a required one on real infrastructure. [Documentation](https://mohdjaved01.github.io/emissiongate/) · [Other examples](https://github.com/MohdJaved01/emissiongate/blob/main/docs/EXAMPLES.md)

This repository is made from [`examples/repositories/minimal`](https://github.com/MohdJaved01/emissiongate/tree/main/examples/repositories/minimal). Please report problems there. Apache-2.0.
