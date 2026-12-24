# ADR-0037: A corpus of plans from public modules, and following a group to its template

- Status: accepted (2026-12-24, under the maintainer's standing approval for E3)
- Date: 2026-12-24
- Builds on ADR-0021 (the 90% target) and ADR-0031 (reading plans)
- Changes no invariant

## Context

ADR-0021 sets a target: 90% of changed EC2, Auto Scaling, RDS and EBS resources get a figure. There was
nothing to measure it on. The synthetic estate is written in the shape the gate was built for.

## Decision

- **The corpus is every example of 18 public Apache-2.0 module repositories**, ten of terraform-aws-modules and
  eight of Cloud Posse, at pinned commits (`tests/corpus/`). Whole repositories, so that nobody picks the examples
  the gate can read. An example that does not plan offline stays in the manifest with its error.
- **A workflow plans them with the real AWS provider and no account.** `tofu test` with `command = plan` gives
  every data source a value and writes the plan as JSON. Nothing is applied. It runs on GitHub with no secrets and
  a read-only token, because it runs other people's code. A person commits the result.
- **The plans are shortened** to what a reader of plans can use. A test checks that every type the gate reads is kept whole.
- **`gaps.json` lists every resource without a figure that should have one**, and the test compares it exactly. So a regression
  shows, and so does an improvement that the documentation does not mention.
- **Two examples are planned with OpenTofu 1.8, 1.10 and 1.13**, and must read the same.

The corpus showed one gap that mattered most. Modules name a group's launch template through a `local`, a
variable, an output or a `dynamic` block, and a plan shows none of these. For a template that the same plan makes:

- **the gate follows variables and outputs** through the module calls that the plan does contain;
- **where a reference is hidden**, the template can only be one that the module makes, or one it is given in an
  argument that names a template. If all of those have one instance type, that is the type. If they differ, or the
  module looks up an existing template with a data source, it is "not quantified";
- **what cannot be followed ends the search**: a reference to another kind of resource or to any data source, or an
  argument that names a template and leads to neither, also makes it "not quantified". `each.value.id` is followed to
  what `for_each` goes over. That is one object with many parts, so there only references to templates count.

## Consequences

- With the code before this change the gate gave a figure to 38% of the target types, and now to over 90%. What is
  left cannot be read from the plan: types chosen by requirements, serverless capacity, a size that AWS sets.
- Hidden references are an inference, not a reading. It is wrong only where a module makes a template of one type
  for something else, is given another one in an argument whose name does not mention a template (`lt_id`), and hides
  which of them the group uses; or where a module goes over an object in which only some groups take their template from
  the plan. With such an object, a reference to anything but a template is taken to belong to another part of it.
- The examples are all new resources of a few module authors. They say little about changes to existing
  infrastructure, and nothing about how often a type is used. Pilots (E10) will.
