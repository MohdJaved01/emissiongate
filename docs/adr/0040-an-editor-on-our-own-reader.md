# ADR-0040: HCL is edited where our own reader found it

- Status: accepted (2026-12-24, under the maintainer's standing approval for E3)
- Date: 2026-12-24
- Builds on ADR-0005 (templates, never free-form HCL) and ADR-0023 (the reader)
- Changes no invariant

## Context

`core/hcl.py` edited with regular expressions made for the synthetic estate: two spaces of indentation, no comments
after a value, a `provider` in every resource. On code that people wrote it could fail, drop a comment, or replace a line inside a
heredoc.

## Options

| Option | Licence | Why not, or why |
|---|---|---|
| [tree-sitter-hcl](https://github.com/tree-sitter-grammars/tree-sitter-hcl) 1.2.0 with tree-sitter | Apache-2.0, MIT | reads well and leaves the edit to us; two compiled packages in the image and in `core/`, and a second opinion on what a file says |
| [hcledit](https://github.com/minamijoyo/hcledit) 0.2.19 | MIT, on HashiCorp's `hclwrite`, MPL-2.0 | a second binary to pin, sign and update, and a process to start, which `core/` may not do |
| [python-hcl2](https://github.com/amplify-education/python-hcl2) 8.3.0 | MIT | reads files into data and writes them again; we did not test how much formatting survives |
| **our reader, with positions** | — | already read by the safety screen and compared with the real `tofu` in tests; no new dependency |

Versions and licences as of 24 December 2026.

## Decision

- **The reader notes where each token is, and the editor replaces the characters of one value there.** Comments,
  indentation, order and line endings stay as they are.
- **Only a value without logic is replaced:** a string, number or word, or a plain reference such as `var.type`. A
  condition, a call or a string with `${…}` is not, because other environments may depend on it. There is then no suggestion.
- **A suggestion must do what it says.** Its plan is read, and the suggestion is shown only if the group has the type,
  number and hours that the figure is for and nothing else with a figure has changed. This finds override files and values used twice.
- **The launch template may have any name and be in another file.** It must be in the root module and used by this group alone.
- **Tags of the launch template protect the group too:** its own, those it gives to instances, and a provider's `default_tags`.
  A protected or unclear one allows no suggestion for the group, not even a schedule.
- **The sweep does the same for its pull requests:** the plan with the fix must show the effect that was decided, and no other.
  Where a schedule may belong to any group, because its group is not clear or its file cannot be read, none is proposed.
- **Code that was not formatted need not be formatted afterwards.** `tofu fmt -check` fails a patch only for a file that was
  clean before.

## Consequences

- Suggestions and the sweep's fixes work on ordinary code, not only on the estate.
- Replacing `var.type` writes the type into the resource. A reviewer may prefer to change the variable, and the comment shows the diff.
- A template whose id is an `output` gets no fix: another project may use it.
- Still without suggestions: resources in modules, `count` and `for_each`, and configuration in JSON.
- `graviton` needs a variable `ami_arm64`, since only the owner knows an image for Arm. Without it its plan fails and it is not shown.
- Each suggestion takes one more OpenTofu command, `show`, and a sweep one more plan, of the code before any fix.
