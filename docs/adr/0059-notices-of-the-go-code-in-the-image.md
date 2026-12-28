# ADR-0059: The image carries the notices of the Go code in its binaries

- Status: accepted (2026-12-28, by the maintainer, who approved the decisions of E8 in advance)
- Date: 2026-12-28
- Builds on ADR-0028 (the image), ADR-0035 (its source code is published beside it) and ADR-0056 (licences)
- Changes no invariant

## Context

OpenTofu and the AWS provider are one file each, with about 600 Go modules of other people linked into them. MIT, BSD, Apache and MPL all ask that whoever passes on a
binary passes on their notices too. The two archives carry only the programs' own licence, and so did our image. The image's SBOM names the modules but has no texts.

## Decision

- **`third_party/go-notices.txt`** holds every licence and notice file of every module, once each, with the address of the module's source. It is in the image,
  as `/usr/share/doc/emissiongate/go-notices.txt`.
- **`scripts/go_notices.py` writes it.** Which modules are in a binary is read from the binary, where Go records it, not from a `go.mod`. Each module is downloaded from Go's
  proxy and must have the hash that the binary names. So the texts belong to the code that is really in it. Two have no such hash: Go's own licence and that of `go-getter`, which OpenTofu keeps in its own
  repository. They are taken from the tag of the version.
- **The file is committed**, so a change is seen in a review and a build needs no download. A test compares it with the archives in the `Dockerfile`: a new version of OpenTofu
  or the provider without new notices fails.
- **ADR-0056's list holds here too.** GPL, LGPL, AGPL, BUSL, SSPL, a licence file nobody knows, or a module without one, stop the script. Today there is
  none: the modules are under Apache-2.0, MIT, BSD, ISC and MPL-2.0. One of them brings a text under CC BY as well.
- **Python packages need nothing more.** Each brings its licence in its own directory. `nvidia-ml-py` is the exception, and has it at the top of its one source file.

## Consequences

- Updating OpenTofu or the provider takes one more step, which downloads about 1 GB: [MAINTAINING.md](../MAINTAINING.md).
- Images up to 0.6.1 do not have the file. The next release will.
- Words tell the script which licence a text is. That can be wrong; the texts themselves are complete either way.

## Alternatives

- **Generate it from the SBOM,** as the plan for E8 said. The SBOM has names and sometimes a licence's id, but no texts, and those are what the licences ask for.
- **Collect them while the image is built.** Then a build depends on 600 downloads, and nobody sees a change.
