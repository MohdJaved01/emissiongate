#!/usr/bin/env bash
# Regenerate the hash-locked requirement files (ADR-0027). Needs uv and network; human-run.
#
#   scripts/lock.sh             keep locked versions that still satisfy pyproject.toml
#   scripts/lock.sh --upgrade   move everything to the newest versions allowed
#
# One lock covers every platform and Python >= 3.12 (--universal). Review the diff like code: these
# are the exact files that CI, the reference workflow and the container image install and run.
set -euo pipefail
cd "$(dirname "$0")/.."
compile() {
  uv pip compile --quiet --universal --python-version 3.12 --generate-hashes \
    --custom-compile-command scripts/lock.sh "$@"
}
compile "$@" pyproject.toml -o requirements/runtime.txt
compile "$@" pyproject.toml --extra dev -c requirements/runtime.txt -o requirements/dev.txt
compile "$@" requirements/build.in -o requirements/build.txt
compile "$@" .github/docs-requirements.in -o .github/docs-requirements.txt # the documentation site
