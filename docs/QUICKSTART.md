# Quickstart

For someone who writes OpenTofu or Terraform code for AWS. Ten minutes, no account with us and no AWS credentials.

**Just look first?** [This pull request](https://github.com/MohdJaved01/emissiongate-example-minimal/pull/1) adds servers to an example repository. Yours will get a comment and a check like that one.

## 1. Try it on your machine

You need Docker, and a git repository with `.tf` files. Without one of your own, take the example:

<!-- quickstart: example -->
```bash
git clone --branch try-me https://github.com/MohdJaved01/emissiongate-example-minimal
cd emissiongate-example-minimal
```

Compare the branch you are on with the default branch:

<!-- quickstart: local -->
```bash
docker run --rm --network none -v "$PWD:/src:ro" --workdir /src \
  ghcr.io/mohdjaved01/emissiongate:0.7.1 gate --local
```

The first time, Docker downloads the image, about 460 MB. It has OpenTofu and the AWS provider in it. After that it takes under a minute, and prints the comment that a pull request would get. The container
has no network, and it cannot write to your directory.

**It says "not evaluated"?** Without network and credentials it cannot plan remote modules, data sources or providers other than AWS. Make the plan yourself, then:

```bash
dir="$(mktemp -d)" # not in the repository: a plan holds secrets in plain text
tofu plan -out="$dir/plan.bin" && tofu show -json "$dir/plan.bin" > "$dir/plan.json" &&
  docker run --rm --network none -v "$dir/plan.json:/plan.json:ro" \
    ghcr.io/mohdjaved01/emissiongate:0.7.1 gate --plan-json /plan.json
rm -r "$dir"
```

`terraform` has the same commands.

## 2. Add it to a repository

| Your code | Take |
|---|---|
| needs only the AWS provider and modules from the same repository, and no data sources | the two workflows below |
| anything else, and your CI has a role to plan with | `emissiongate-publish.yml` as below, and for the first one [plan-JSON mode](PLAN_JSON.md#github-actions) |

On the default branch, because the second workflow runs only from there:

<!-- quickstart: workflows -->
```bash
mkdir -p .github/workflows
for f in emissiongate-gate.yml emissiongate-publish.yml; do
  curl -sSf -o ".github/workflows/$f" \
    "https://raw.githubusercontent.com/MohdJaved01/emissiongate/main/examples/workflows/$f"
done
```

Read them, commit them and push. They are short, and they run in your CI. They name one version of EmissionGate by its commit, so nothing changes until you change it. If your organisation allows only certain
actions, allow `MohdJaved01/emissiongate` and GitHub's own.

## 3. Open a pull request

Change an instance type or a number of servers, and open a pull request. After one to two minutes it has a comment and a check named `EmissionGate / carbon`.

| Net change a year | Check |
|---|---|
| less than 25 kgCO2e, or a decrease | passes |
| 25 to 100 kgCO2e | passes, with a warning |
| 100 kgCO2e or more | fails, until a person accepts it with a reason |

To accept: add the label `eg/carbon-accepted` (create it once, in any colour), and submit a review on the last commit that says why. The same person does both, and needs write access. In production, and for a resource
without an `Environment` tag, it cannot be the author. [All the rules](USING_THE_GATE.md#turning-a-red-check-green).

## Next

- **Better figures.** New resources are assumed to be half busy, and have a range. [Give the gate measured loads](USING_THE_GATE.md#loads) for those that exist.
- **Your own thresholds:** the [cookbook](POLICY_COOKBOOK.md).
- **Do not require the check yet.** It informs, and nothing waits for it. That is how a [pilot](PILOT.md) starts.
- **To remove it,** delete the two workflow files. Nothing else was installed.
