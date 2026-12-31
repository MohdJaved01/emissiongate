# Checking a change before you push

For people who write infrastructure code. The gate can compare your commits with the default branch on
your own machine and print the comment a pull request would get. Nothing is sent anywhere.
Why it works this way: [ADR-0034](adr/0034-local-use.md).

```bash
emissiongate gate --local
```

In a repository with several projects it checks each one you changed.

It compares the current commit with the point where your branch left the default branch, and takes the
thresholds from `.emissiongate/config.yml` at that point ([CONFIGURATION.md](CONFIGURATION.md)).

- It reads commits. It lists infrastructure files with uncommitted changes, which are not included.
- It informs. The exit code is 0 whatever the figure is; with `--strict` it is 1 when the check on the pull
  request would fail. Exit code 2 means it could not run, for example because OpenTofu is missing.
- Without telemetry on your machine, loads are assumed and figures are ranges. The pull request's
  comment can differ where your pipeline gives the gate telemetry or an organisation's configuration.
- `--base NAME` compares with another branch. `--estate-dir DIR` names another repository.
- Two local runs at the same time wait for each other.
- It takes as long as two to four OpenTofu plans. If no `.tf`, `.tofu` or `.tfvars` file changed, it ends at once.

## Before every push, with pre-commit

Add this to `.pre-commit-config.yaml`, then run `pre-commit install --hook-type pre-push`:

```yaml
repos:
  - repo: https://github.com/MohdJaved01/emissiongate
    rev: 330e06d05f4b0556e56f1002a04f9c55558fa8e0 # v0.10.1
    hooks:
      - id: emissiongate-docker
        # args: [--strict] # stop a push whose check would fail
```

`emissiongate-docker` needs only Docker. It checks the commit you are on: pre-commit does not tell a container what
is pushed, so `git push origin other-branch` is not checked. Its results are printed, not kept. The first run builds the image, which takes a few minutes. It works in a
normal clone, not in a linked git worktree, because the container sees only the folder you push from.

`emissiongate` runs with your own OpenTofu, and pre-commit installs the package from this repository. That is
faster after the setup below. pre-commit resolves the dependencies itself, so they are not the locked
versions that CI and the image use. If your machine blocks the `emissiongate` command, run
`python -I -m emissiongate` instead; the hook already does. Keep the `-I`: without it, Python imports modules from the
folder you are in, which may hold someone else's branch.

## Setup without Docker

1. Install [OpenTofu](https://opentofu.org/docs/intro/install/) 1.8 or later. A `terraform` binary is not used.
2. Get the package: `pip install` a checkout of this repository, or let pre-commit do it.
3. Download the AWS provider once, about 800 MB. This is the only step that uses the network:

   ```bash
   dir="${XDG_CACHE_HOME:-$HOME/.cache}/emissiongate/.tofu-providers" # Windows: %LOCALAPPDATA%\emissiongate\.tofu-providers
   mkdir -p "$dir" && cd "$(mktemp -d)"
   emissiongate versions-tf > versions.tf
   tofu providers mirror "$dir"
   ```

Results go to `runs/` in the same folder. To use other places, set `EG_TOFU_PLUGIN_DIR`, `EG_RUNS_DIR` or
`EG_DATA_DIR` (telemetry) in your environment, as absolute paths outside the repository. A `.env` file is not
read.
