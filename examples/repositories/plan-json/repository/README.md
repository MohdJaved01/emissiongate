# A pipeline that makes its own plans

An example for [EmissionGate](https://github.com/MohdJaved01/emissiongate), which says what an infrastructure change does to electricity use and emissions, in the pull request. **Everything here is made up**, and nothing is ever applied.

The code uses a module of the public registry. The gate does not plan that itself, because it has no network. So the workflow plans, as yours probably does already, and the gate reads the plan.

| File | What it is |
|---|---|
| `main.tf` | web servers, from `terraform-aws-modules/autoscaling` |
| `.github/workflows/emissiongate-gate.yml` | plans, then gives the plan to the gate |
| `.github/workflows/emissiongate-publish.yml` | writes the comment and the check. Never sees the code or the plan |

There is no AWS account behind this example and so no state. The workflow therefore plans the commit before and the commit after. With real state one plan is enough:
[how](https://github.com/MohdJaved01/emissiongate/blob/main/docs/PLAN_JSON.md).

## See it

**[Pull request 1](../../pull/1)** moves the servers to ARM processors. The comment says how much less electricity that is.

**What to know first:** in this setup the pull request's code runs in your plan job. Whoever may push a branch could make it change the plan, and with it the figure. If your code can be planned without network, the
[smallest setup](https://github.com/MohdJaved01/emissiongate-example-minimal) is safer.

## Use it

*Use this template*, or copy the files. Then

1. change `data-origin: synthetic` to `customer` in both workflows, or the comment calls your figures synthetic;
2. replace the code with yours;
3. open a pull request that changes it. The workflows have to be on the default branch first.

Before version 1.0, do not make the check a required one on real infrastructure. [Documentation](https://mohdjaved01.github.io/emissiongate/) · [Other examples](https://github.com/MohdJaved01/emissiongate/blob/main/docs/EXAMPLES.md)

This repository is made from [`examples/repositories/plan-json`](https://github.com/MohdJaved01/emissiongate/tree/main/examples/repositories/plan-json). Please report problems there. Apache-2.0.
