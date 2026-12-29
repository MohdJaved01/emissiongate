# Example repositories

Small repositories with EmissionGate in them, to look at or to copy. All infrastructure in them is made up, and none of it exists. Each has an open pull request with the gate's comment and check.

| Repository | For you, if | Its pull request |
|---|---|---|
| [minimal](https://github.com/MohdJaved01/emissiongate-example-minimal) | your code needs only the AWS provider and modules from the same repository | [six servers instead of two](https://github.com/MohdJaved01/emissiongate-example-minimal/pull/1) |
| [monorepo](https://github.com/MohdJaved01/emissiongate-example-monorepo) | several directories are planned on their own, and production needs a stricter rule | [one line of a module that both environments use](https://github.com/MohdJaved01/emissiongate-example-monorepo/pull/1). Production needs an acceptance |
| [plan-json](https://github.com/MohdJaved01/emissiongate-example-plan-json) | your code uses remote modules, data sources or real state, so your pipeline plans it | [servers move to ARM](https://github.com/MohdJaved01/emissiongate-example-plan-json/pull/1) |
| [forks](https://github.com/MohdJaved01/emissiongate-example-forks) | strangers open pull requests, and your own branches are planned with credentials | [a third server](https://github.com/MohdJaved01/emissiongate-example-forks/pull/1), from a branch. Not tried with a real fork yet |

To use one, press *Use this template*, and follow *Use it* in its README.

There is also the [demo estate](https://github.com/MohdJaved01/emissiongate-demo-estate), a larger made-up company. It installs EmissionGate [without the Action](USING_THE_GATE.md#without-the-action).

Their source is [`examples/repositories`](../examples/repositories) in this repository, where problems should be reported.
