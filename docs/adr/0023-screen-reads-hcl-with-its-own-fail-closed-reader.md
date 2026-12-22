# ADR-0023: The safety screen reads HCL with its own fail-closed reader and an allowlist

- Status: accepted (2026-12-22, by the maintainer)
- Date: 2026-12-22
- Replaces: the interim regex screen in `core/safety.py` (E1, THREAT_MODEL B1)
- Changes no invariant. It implements invariants 6, 10 and 15 for untrusted pull requests.

## Context

Before planning a pull request, the gate screens its configuration so that planning cannot reach a
network or read files outside the configuration (GATE §6). The interim screen used regular
expressions. As a result it refused every format it could not read (`*.tf.json`, `*.tofu`,
`*.tofu.json`). It also missed what template files do: `templatefile()` evaluates the template with
every function available, so a template could call `file("/proc/self/environ")`. E1 asks for a
parser-based allowlist that covers every file OpenTofu loads, and for the parser's licence to be
checked.

The choice of parser is a security decision. The danger is not a crash but a *differential*: if the
screen parses a file differently from OpenTofu, a block that OpenTofu plans can be hidden from the
screen. Options:

1. **python-hcl2** (MIT, built on lark, MIT). It is a general parser, but it re-renders expressions
   as strings and loses the token structure the screen needs. Its grammar is a separate
   implementation of HCL, so differentials are expected. It would also be a new dependency in the
   supply chain (E7). And `core/` may import only the standard library, pydantic and yaml
   (core/AGENTS.md), so it could not sit in `core/`.
2. **Call OpenTofu itself** (for example, run `tofu validate` first, or ask tofu for its parsed
   form). There is no command that prints the parsed configuration, and running tofu on unscreened
   input is what the screen exists to prevent.
3. **A small reader in `core/`, written for the screen.** It recovers only what the screen needs:
   blocks, labels, arguments, expression tokens, string templates and function calls. Where it
   might disagree with OpenTofu, it errs towards seeing more code, and it refuses anything it cannot
   read with certainty.

## Decision

Option 3: `core/hclparse.py`, standard library only, Apache-2.0 like the rest of the code, with no new
dependency.

- **Native and JSON syntax.** JSON keeps duplicate keys (OpenTofu merges them), and `//` is skipped
  only where OpenTofu treats it as a comment.
- **Errs towards code.** A heredoc ends at the earliest line that could end it. A multi-line block
  comment counts as a newline. A newline between a function name and `(` still makes a call.
- **Refuses what it cannot be sure of.** It refuses control characters other than tab and newline,
  a carriage return without a line feed, Unicode line separators and a byte-order mark. It also
  refuses non-ASCII identifiers, unknown escapes, unbalanced brackets, files over 1,000,000
  characters and nesting deeper than 64.
- **Differential tests against real OpenTofu.** `tests/security/test_hcl_differential.py` plans
  each tricky case with the real `tofu` binary. The cases cover heredoc markers, comment markers
  inside strings, odd whitespace, CRLF and JSON comment keys. A case fails if OpenTofu sees a block
  that the reader misses.

`core/safety.py` becomes an allowlist over that structure:

- **Blocks.** Allowed: `terraform` (with `required_version` and `required_providers: aws` only),
  `provider "aws"`, `variable`, `locals`, `output`, `resource` (`aws_*` and `terraform_data`),
  local `module` and `moved`. Everything else is refused, including `data`, `import`, `check`,
  `ephemeral`, `removed`, backends, `cloud` and `encryption`.
- **The AWS provider.** It allows only `region`, `alias`, dummy `access_key`/`secret_key`, the
  `skip_*` flags, `default_tags` and `ignore_tags`. `skip_credentials_validation`,
  `skip_requesting_account_id` and `skip_metadata_api_check` must be literally `true`. The root module
  needs a default `provider "aws"` block in that form. Without one, the provider would search the
  runner for credentials and contact STS or the instance metadata service.
- **Functions.** It allows OpenTofu's built-in functions that read nothing outside their arguments,
  and refuses every other name: `abspath`, `pathexpand`, `templatestring`, provider-defined
  functions, and any function added later. File functions need a path the screen can see and that
  stays inside the configuration. `templatefile()` templates are read and their calls screened. In
  variable `type` constraints, the type constructors are allowed.
- **Variable files.** Auto-loaded variable files (`terraform.tfvars`, `*.auto.tfvars`, and their
  `.json` forms) may hold arguments only, with no calls.
- **Text.** Files are decoded as strict UTF-8, which is what OpenTofu reads. A file that is not UTF-8
  is refused.
- **Only loaded files count towards requirements.** OpenTofu skips dot-files, and loads `x.tofu`
  instead of `x.tf` in the same directory. Such files are still screened, but the default provider
  the screen requires never comes from one of them.
- **Module sources.** A source is `./` or `../` followed by plain path characters only. OpenTofu
  turns `\` into `/` before cleaning the path, so a source with a backslash could leave the
  configuration.
- **Provider sources.** A `required_providers` source is absent or names `hashicorp/aws`.
- **Dummy keys.** They are non-empty plain strings. An empty key counts as unset, and the provider
  then searches the runner for credentials.

A refusal makes the pull request "not evaluated", as before. By policy that fails the check
(ADR-0022).

## Consequences

- `*.tf.json`, `*.tofu` and `*.tofu.json` are now planned when they pass, instead of always being
  refused.
- The allowlist is stricter than the interim screen. It now refuses configurations with no offline
  `provider "aws"` block, unknown functions, and resources from other providers. Real-world
  configurations, which have backends, data sources, real provider settings and other providers,
  stay "not evaluated" in sandbox mode. Two items should lift that: sandboxed planning, where
  EmissionGate generates the provider configuration (E1), and plan-JSON mode, where the
  customer's own pipeline plans (E2).
- Each OpenTofu release can add syntax or functions. A new function is refused until it is added
  here. Upgrading OpenTofu should include running the differential tests.
- We maintain about 450 lines of parser. That is the price of having no dependency, and of a reader
  whose every choice is in favour of the screen.
