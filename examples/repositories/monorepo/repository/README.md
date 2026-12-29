# Several projects in one repository

An example for [EmissionGate](https://github.com/MohdJaved01/emissiongate), which says what an infrastructure change does to electricity use and emissions, in the pull request. **Everything here is made up**, and nothing is ever applied.

Two environments that use one module. Each is planned on its own, and production has a stricter rule.

| File | What it is |
|---|---|
| `modules/web/` | the web service |
| `envs/dev/`, `envs/prod/` | one server in dev, four in production |
| `.emissiongate/config.yml` | which directories are projects, and the rule for production |
| `.github/workflows/` | the same two files as in the [smallest setup](https://github.com/MohdJaved01/emissiongate-example-minimal) |

## See it

**[Pull request 1](../../pull/1)** changes one line of the module, so both environments change. The comment has a section for each. The check is red because of production, and stays red until somebody who is not the author accepts it.

## Use it

*Use this template*, or copy the files. Then

1. change `data-origin: synthetic` to `customer` in both workflows, or the comment calls your figures synthetic;
2. replace the code with yours;
3. open a pull request that changes it. The workflows have to be on the default branch first.

Before version 1.0, do not make the check a required one on real infrastructure. [Documentation](https://mohdjaved01.github.io/emissiongate/) · [Other examples](https://github.com/MohdJaved01/emissiongate/blob/main/docs/EXAMPLES.md)

This repository is made from [`examples/repositories/monorepo`](https://github.com/MohdJaved01/emissiongate/tree/main/examples/repositories/monorepo). Please report problems there. Apache-2.0.
