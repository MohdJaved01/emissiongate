#!/usr/bin/env bash
# Prove that an installed wheel needs no checkout (ENTERPRISE_READINESS E2, ADR-0026).
#
#   PATH="$VENV/bin:$PATH" EG_TOFU_PLUGIN_DIR=/path/to/mirror scripts/check_wheel.sh
#
# Run it from an empty directory, with the wheel installed in $VENV. It runs the offline demo and
# the gate there. CI runs it in scripts/sandbox.sh, where the repository is not visible at all, so
# anything still read from it fails. It needs tofu and the provider mirror, and no network.
set -euo pipefail
fail() { echo "check_wheel.sh: $*" >&2; exit 1; }

[ -z "$(ls -A)" ] || fail "run this from an empty directory"
where="$(python -I -c 'import emissiongate; print(emissiongate.__file__)')"
case "$where" in
  */site-packages/emissiongate/__init__.py) echo "installed at $where" ;;
  *) fail "not an installed wheel: $where" ;;
esac

# The engine carries on without some of these (no snapshot: no time-shift saving; no defaults.env: no
# model names), so a run alone would not notice that the wheel left them out.
python -I - <<'PY'
from importlib.metadata import files

from emissiongate.config import PACKAGE_DATA, load_settings

s = load_settings(ci=True)
inputs = [s.policy_path, s.suppressions_path, s.versions_tf, PACKAGE_DATA / "defaults.env"]
inputs += [next(s.factors_dir.glob("ccf_aws_*.json")), next(s.grid_snapshot_dir.glob("uk_*.json"))]
inputs += [s.factors_dir / "README.md", s.grid_snapshot_dir / "README.md"]
for path in inputs:
    assert path.is_relative_to(PACKAGE_DATA) and path.stat().st_size, path
licences = {f.name for f in files("emissiongate") or [] if "licenses" in f.parts}
assert licences == {"LICENSE", "NOTICE", "THIRD_PARTY.md"}, licences
print(f"{len(inputs)} shipped inputs and {len(licences)} licence files present")
PY

echo "== offline demo"
emissiongate estate --seed 42
emissiongate run --mode offline --seed 42 --approve
emissiongate score --latest
drafts="$(find runs -path '*/prs/*.md' | wc -l)"
[ "$drafts" -eq 4 ] || fail "the offline demo wrote $drafts pull request drafts, not 4"

echo "== gate"
emissiongate versions-tf | cmp - .estate/versions.tf || fail "versions-tf is not the estate's"
git init -q -b main repo
cp .estate/*.tf repo/
commit() { git -C repo add -A; git -C repo -c user.name=wheel -c user.email=wheel@example.invalid commit -q -m "$1"; }
commit base
git -C repo checkout -q -b pr
sed -i -E 's/^( *(min_size|max_size|desired_capacity) *= *).*/\110/' repo/legacy_worker.tf
commit "scale out"
emissiongate gate --ci --estate-dir repo --base main --head pr
python -I - <<'PY'
import json
from pathlib import Path

(path,) = Path("runs").glob("*/evaluation.json")
result = json.loads(path.read_text(encoding="utf-8"))["result"]
print(result["status"], round(result["net_kg_co2e_yr"], 3))
assert result["status"] == "pass_with_warning", result["status"]
assert abs(result["net_kg_co2e_yr"] - 59.195) < 5e-3, result["net_kg_co2e_yr"]
PY
echo "the installed wheel is self-contained"
