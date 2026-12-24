"""Builds the corpus: plans of the examples in `sources.json`, made with no AWS account (ADR-0037).

Not a test, and it needs the network, so it runs in `.github/workflows/corpus.yml`:

    python tests/corpus/build.py OUT_DIR --tofu 1.13.0

It downloads each repository at its pinned commit and lets OpenTofu fetch modules and providers. It
then plans with the real AWS provider, dummy keys and no requests: a generated test file has one run
with `command = plan` and gives every data source a value. Nothing is applied, and there is nothing
to apply it to. What is kept of a plan is what a reader of plans can use (`keep`).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
NEWEST = "1.13.0"  # the version every example is planned with
FLAGS = (
    "skip_credentials_validation",
    "skip_metadata_api_check",
    "skip_region_validation",
    "skip_requesting_account_id",
)
OFFLINE = '  access_key = "mock"\n  secret_key = "mock"\n' + "".join(
    f"  {f} = true\n" for f in FLAGS
)
ACCOUNT = "123456789012"  # the placeholder in AWS's own documentation
AMI = "ami-00000000000000000"
# Data sources the provider answers without a request.
LOCAL = {
    "aws_arn",
    "aws_default_tags",
    "aws_iam_policy_document",
    "aws_partition",
    "aws_region",
    "aws_service_principal",
}
REGION = re.compile(r'"((?:us|eu|ap|ca|sa|me|af)-[a-z]+-\d)"')
# Types whose attributes are kept whole. Of all others only what says where they are is kept.
WHOLE = re.compile(
    r"aws_(instance|spot_instance_request|spot_fleet_request|ec2_fleet|launch_template"
    r"|launch_configuration|autoscaling_group|autoscaling_schedule|ebs_volume|db_instance"
    r"|rds_cluster|rds_cluster_instance|rds_global_cluster|docdb_cluster_instance"
    r"|neptune_cluster_instance|eks_node_group|eks_cluster|ecs_service|ecs_task_definition"
    r"|ecs_cluster|ecs_capacity_provider|ecs_cluster_capacity_providers|lambda_function"
    r"|elasticache_cluster|elasticache_replication_group|elasticache_serverless_cache"
    r"|opensearch_domain|elasticsearch_domain|redshift_cluster|redshiftserverless_workgroup"
    r"|sagemaker_endpoint_configuration|sagemaker_endpoint|msk_cluster|s3_bucket"
    r"|s3_bucket_lifecycle_configuration|appautoscaling_target|appautoscaling_scheduled_action)"
)
PLACE = ("region", "arn", "availability_zone")


def values(tf_type: str, region: str) -> dict:
    """What a data source answers. Anything not listed gets a generated value."""
    zones = [f"{region}{z}" for z in "abc"]
    return {
        "aws_availability_zones": {"names": zones, "zone_ids": ["az1", "az2", "az3"]},
        "aws_caller_identity": {
            "account_id": ACCOUNT,
            "arn": f"arn:aws:iam::{ACCOUNT}:root",
            "id": ACCOUNT,
        },
        "aws_iam_session_context": {"issuer_arn": f"arn:aws:iam::{ACCOUNT}:root"},
        "aws_ami": {"id": AMI, "image_id": AMI, "root_device_name": "/dev/xvda"},
        "aws_ssm_parameter": {"value": AMI, "insecure_value": AMI},
        "aws_vpc": {"id": "vpc-00000000", "cidr_block": "10.0.0.0/16"},
        "aws_subnets": {"ids": ["subnet-00000001", "subnet-00000002", "subnet-00000003"]},
        "aws_subnet": {
            "id": "subnet-00000001",
            "cidr_block": "10.0.1.0/24",
            "availability_zone": zones[0],
            "vpc_id": "vpc-00000000",
        },
        "aws_security_group": {"id": "sg-00000000"},
        "aws_kms_key": {"arn": f"arn:aws:kms:{region}:{ACCOUNT}:key/x"},
        "aws_iam_role": {"arn": f"arn:aws:iam::{ACCOUNT}:role/x"},
        "aws_iam_policy": {"arn": f"arn:aws:iam::{ACCOUNT}:policy/x"},
        "aws_route53_zone": {"zone_id": "Z00000000", "name": "example.com"},
        "aws_ecrpublic_authorization_token": {"user_name": "x", "password": "x"},
    }.get(tf_type, {})


def _hcl(value: object) -> str:
    return json.dumps(value)  # strings and lists of strings are the same in HCL


def _tofu(args: list[str], cwd: Path, seconds: int) -> subprocess.CompletedProcess[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AWS_", "GITHUB_", "ACTIONS_"))}
    env |= {"CHECKPOINT_DISABLE": "1", "TF_IN_AUTOMATION": "1", "AWS_EC2_METADATA_DISABLED": "true"}
    return subprocess.run(["tofu", *args], cwd=cwd, env=env, capture_output=True, timeout=seconds)


def prepare(example: Path) -> tuple[str | None, list[str], dict[str, str]]:
    """(error, arguments for the plan, module versions). Writes the offline provider and test."""
    (example / "outputs.tf").unlink(
        missing_ok=True
    )  # they make no resource, and some no longer plan
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(example.glob("*.tf")))
    var_files = sorted(p.name for p in example.glob("*.tfvars"))
    given = "\n".join((example / n).read_text(encoding="utf-8") for n in var_files)
    found = REGION.findall(text) or REGION.findall(given)
    region = found[0] if found else "eu-west-1"
    aliases = re.findall(r'^provider\s+"aws"\s*\{(.*?)^\}', text, re.S | re.M) or [""]
    blocks = []
    for body in aliases:
        alias = re.search(r'^\s*alias\s*=\s*"([^"]+)"', body, re.M)
        blocks.append(
            'provider "aws" {\n' + (f'  alias = "{alias[1]}"\n' if alias else "") + OFFLINE + "}\n"
        )
    if 'provider "aws"' not in text:  # an override needs something to override
        (example / "corpus.tf").write_text(
            f'provider "aws" {{\n  region = "{region}"\n}}\n', encoding="utf-8"
        )
    (example / "corpus_override.tf").write_text("\n".join(blocks), encoding="utf-8")
    done = _tofu(["init", "-no-color", "-backend=false", "-input=false"], example, 600)
    if done.returncode:
        return "init: " + _short(done.stderr or done.stdout), [], {}
    modules = json.loads((example / ".terraform/modules/modules.json").read_text(encoding="utf-8"))
    overrides, versions = [], {}
    for m in modules["Modules"]:
        prefix = "".join(f"module.{p}." for p in m["Key"].split(".") if p)
        if m.get("Version"):
            versions[f"{m['Source']}"] = m["Version"]
        for f in sorted((example / m["Dir"]).glob("*.tf")):
            code = f.read_text(encoding="utf-8")
            for tf_type, name, written in re.findall(
                r'^data\s+"(\w+)"\s+"([\w-]+)"\s*\{(\}|.*?^\})', code + "\n", re.S | re.M
            ):
                if tf_type in LOCAL or not tf_type.startswith("aws_"):
                    continue
                pairs = values(tf_type, region)
                if tf_type == "aws_ssm_parameter" and f"jsondecode(data.{tf_type}" in code:
                    pairs = dict.fromkeys(pairs, json.dumps({"image_id": AMI}))
                body = "".join(  # an argument of the block cannot be given a value
                    f"    {k} = {_hcl(v)}\n"
                    for k, v in pairs.items()
                    if not re.search(rf"^\s*{k}\s*=", written, re.M)
                )
                overrides.append(
                    f"override_data {{\n  target = {prefix}data.{tf_type}.{name}\n"
                    f"  values = {{\n{body}  }}\n}}\n"
                )
    (example / "corpus.tftest.hcl").write_text(
        "\n".join([*overrides, 'run "plan" {\n  command = plan\n}\n']), encoding="utf-8"
    )
    # A repository may have several files for one example; the first is the one its docs use.
    return None, [f"-var-file={n}" for n in var_files[:1]], versions


def _short(raw: bytes) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", raw.decode("utf-8", "replace"))
    return " ".join(text.replace("│", " ").split())[:200]


def plan(example: Path, args: list[str]) -> tuple[dict | None, str]:
    done = _tofu(["test", "-json", "-verbose", "-filter=corpus.tftest.hcl", *args], example, 600)
    found, errors = None, []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        event = json.loads(line)
        found = event.get("test_plan") or found
        diagnostic = event.get("diagnostic") or {}
        if diagnostic.get("severity") == "error":
            errors.append(f"{diagnostic['summary']}: {diagnostic.get('detail', '')}")
    if done.returncode or found is None:
        return None, "plan: " + " | ".join(" ".join(e.split()) for e in errors)[:200]
    return found, ""


def keep(doc: dict) -> dict:
    """The parts of a plan that say what runs where. The rest is most of its size."""
    changes = []
    for r in doc.get("resource_changes") or []:
        if r["mode"] != "managed":
            continue
        change = r["change"]
        if not WHOLE.fullmatch(r["type"]):
            after = {k: v for k, v in (change.get("after") or {}).items() if k in PLACE}
            change = {"actions": change["actions"], "before": change.get("before"), "after": after}
        changes.append({k: v for k, v in r.items() if k != "change"} | {"change": change})
    parts = ("format_version", "terraform_version", "variables", "errored", "configuration")
    return {k: doc[k] for k in parts if k in doc} | {"resource_changes": changes}


def clean(text: str) -> str:
    """Without the account numbers and resource ids that some examples are written with."""
    text = re.sub(r"(?<![0-9])[0-9]{12}(?![0-9])", ACCOUNT, text)
    ids = r"\b(ami|eni|i|igw|lt|sg|subnet|vol|vpc)-([0-9a-f]{17}|[0-9a-f]{8})\b"
    return re.sub(ids, lambda m: f"{m[1]}-{'0' * len(m[2])}", text)


def write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = clean(json.dumps(doc, separators=(",", ":"), sort_keys=True))
    path.write_bytes(gzip.compress(raw.encode(), 9, mtime=0))


def fetch(repository: dict, into: Path) -> Path:
    url = f"https://codeload.github.com/{repository['name']}/tar.gz/{repository['commit']}"
    with urllib.request.urlopen(url, timeout=60) as reply:
        data = reply.read()
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(into, filter="data")
    (root,) = into.iterdir()
    licence = (root / "LICENSE").read_text(encoding="utf-8")
    if "Apache License" not in licence:
        raise SystemExit(f"{repository['name']}: not the licence sources.json says")
    return root


def main() -> int:
    parser = argparse.ArgumentParser(description="Plan public module examples offline")
    parser.add_argument("out", type=Path)
    parser.add_argument("--tofu", required=True, help="the OpenTofu version that is installed")
    parser.add_argument("--only", help="part of a repository's name")
    args = parser.parse_args()
    sources = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
    wanted = sources["tofu"][args.tofu]
    ready, manifest = [], []
    with tempfile.TemporaryDirectory(prefix="corpus-") as tmp:
        os.environ.setdefault("TF_PLUGIN_CACHE_DIR", str(Path(tmp) / "plugins"))
        Path(os.environ["TF_PLUGIN_CACHE_DIR"]).mkdir(exist_ok=True)
        for n, repository in enumerate(sources["repositories"]):
            full, short = repository["name"], repository["name"].split("/")[1]
            if (wanted != "*" and full not in wanted) or (args.only or "") not in short:
                continue
            into = Path(tmp) / str(n)
            into.mkdir()
            root = fetch(repository, into)
            for example in sorted(p for p in (root / "examples").iterdir() if p.is_dir()):
                if not list(example.glob("*.tf")):
                    continue
                entry = {
                    "repository": repository["name"],
                    "tag": repository["tag"],
                    "commit": repository["commit"],
                    "example": example.name,
                    "tofu": args.tofu,
                }
                manifest.append(entry)
                try:  # one at a time: the plugin cache is not safe for two inits
                    error, options, versions = prepare(example)
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    error, options, versions = f"init: {type(exc).__name__}", [], {}
                entry["modules"] = versions
                if error:
                    entry["error"] = error
                else:
                    ready.append((entry, example, options))
                sys.stderr.write(f"{short}/{example.name}: {error or 'ready'}\n")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {pool.submit(plan, example, options): entry for entry, example, options in ready}
            for job in concurrent.futures.as_completed(jobs):
                entry = jobs[job]
                try:
                    doc, error = job.result()
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    doc, error = None, f"plan: {type(exc).__name__}"
                if doc is None:
                    entry["error"] = error
                else:
                    name = f"{entry['repository'].replace('/', '--')}--{entry['example']}"
                    suffix = "" if wanted == "*" else f"--tofu-{args.tofu}"
                    entry["file"] = f"{name}{suffix}.json.gz"
                    write(args.out / entry["file"], keep(doc))
                sys.stderr.write(f"{entry['repository']}/{entry['example']}: {error or 'ok'}\n")
        shutil.rmtree(tmp, ignore_errors=True)
        Path(tmp).mkdir(exist_ok=True)
    manifest.sort(key=lambda e: (e["repository"], e["example"]))
    args.out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=1, sort_keys=True) + "\n"
    (args.out / f"manifest-{args.tofu}.json").write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
