# ADR-0039: Several projects in one pull request, and regions from variables

- Status: accepted (2026-12-24, under the maintainer's standing approval for E3)
- Date: 2026-12-24
- Builds on ADR-0024 (offline planning), ADR-0031 (plans made elsewhere) and ADR-0033 (configuration)
- Changes no invariant

## Context

The gate planned the top directory of a repository. Many repositories hold several root modules ("projects"): one
directory per environment, or one directory with a workspace and a variable file for each. For those the gate said
"not evaluated", or looked at the wrong code.

## Decision

- **A project is a directory that is planned on its own**, with an optional workspace and variable files. A repository can list
  its projects in `.emissiongate/config.yml`. Otherwise they are found: the top directory, and every directory with a
  provider, backend or cloud block that no other directory calls as a module.
- **A project is evaluated when the pull request changes a file it uses:** its own, one of a module it reaches, a variable file
  it names, or a file whose name is in its code. The base commit counts as much as the head, so a removed project shows
  its decrease.
- **One comment and one check.** The comment has a section for each changed project. The thresholds apply to the total of the
  pull request, because it is merged as a whole. Otherwise an increase could be split over projects.
- **A project that cannot be evaluated makes the result "not evaluated"**, and the others are still shown. If their
  increase alone needs an acknowledgement, the result is "acknowledgement required", also where the configuration makes "not
  evaluated" neutral. An acknowledgement never turns a result with an unread project into a pass.
- **The screen reads what the plan of a project loads:** its directory, every local module it reaches, and its variable
  files. It no longer refuses a project for code in a directory that its plan never opens. A module directory must exist
  exactly as written, because Windows and macOS would open `net` for `./Net`.
- **Changed code that belongs to no project is never left out in silence.** Without a list the result is "not evaluated" and the
  comment says how to list projects. With a list it is a note, because the list was a decision. That covers configuration,
  variable files, Terragrunt files, files that such code reads, and links or submodules that can bring code.
- **A project that the pull request adds is evaluated although the list does not have it yet.** The list comes from the
  base commit, so otherwise a new directory would pass unseen.
- **A project whose files become symlinks or a submodule cannot be evaluated.** It is not a project removed.
- **With plans made elsewhere, a directory holds one JSON file for each project.** The file name is the project's name. If the
  configuration lists projects, one that is changed and has no plan is "not evaluated", and one plan file is not enough
  when several have changed, or when it could be the plan of another project. Anything in the directory that is not a plan is refused.
- **A provider's region may be a variable.** The plan gives the variables' values but only names what the region refers to, and
  `replace(var.region, …)` refers to the same variable as `var.region`. So the code decides: the region is taken only if
  every block of that provider says exactly `var.NAME` or `"${var.NAME}"`. If it is not known which directory was planned,
  and one directory cannot be read, no region is taken from the code.

## Alternatives

- *Read Atlantis's or Terragrunt's project files.* Each is a format of its own that changes with its tool. A short list in our own
  file is clear, and a team that uses Atlantis can give its plans instead.
- *One comment per project.* A pull request that changes a shared module would get dozens.
- *Thresholds per project.* This is a question of policy, and belongs with the policy hierarchy (E5).

## Consequences

- A repository with one project at the top gets the same comment and figures as before.
- Each project takes two plans, so a change to a shared module of ten projects takes about twenty.
- Telemetry is used only when the repository has one project: it names resources without saying whose they are.
- There are no suggestions for a directory that several projects use, because the edit would change all of them.
- A file outside a project that the code reads by a computed name does not count as a change to it.
- `GateResult` has `projects`, and changes, projections and suggestions name theirs. Evaluate and publish must be the same
  version, as before.
