"""E1 parser-based screen (ADR-0023): every file OpenTofu loads passes an allowlist, or the PR is
not planned. One test per control in THREAT_MODEL B1."""

from __future__ import annotations

import pytest

from emissiongate.core.safety import loaded_by_tofu, problems

PROVIDER = (
    'provider "aws" {\n'
    '  region                      = "eu-west-1"\n'
    '  access_key                  = "synthetic"\n'
    '  secret_key                  = "synthetic"\n'
    "  skip_credentials_validation = true\n"
    "  skip_requesting_account_id  = true\n"
    "  skip_metadata_api_check     = true\n"
    "}\n"
)
OK = 'resource "aws_instance" "x" {\n  ami = "ami-1"\n}\n'
JSON_PROVIDER = (
    '{"provider": {"aws": {"region": "eu-west-1", "access_key": "s", "secret_key": "s",'
    ' "skip_credentials_validation": true, "skip_requesting_account_id": true,'
    ' "skip_metadata_api_check": true}}}'
)


def _path(key: str) -> str:
    if "." in key:
        return key
    stem, ext = key.replace("__", "/").rsplit("_", 1)
    return f"{stem}.{ext}"


def screen(**files: str) -> list[str]:
    """`problems` for the offline provider plus `files`; keyword `m__main_tf` is `m/main.tf`."""
    return problems({"providers.tf": PROVIDER} | {_path(k): v for k, v in files.items()})


def test_offline_estate_shape_passes() -> None:
    assert problems({"providers.tf": PROVIDER, "main.tf": OK}) == []


# --- every format OpenTofu loads is read, not refused --------------------------------------


@pytest.mark.parametrize("name", ["leak.tf.json", "leak.tofu.json"])
def test_json_configuration_is_screened(name: str) -> None:
    found = problems({"providers.tf": PROVIDER, name: '{"data": {"http": {"x": {"url": "u"}}}}'})
    assert any(f.startswith(name) and "data sources" in f for f in found), found
    assert problems({"providers.tf": PROVIDER, name: '{"locals": {"team": "platform"}}'}) == []


def test_tofu_files_are_screened() -> None:
    found = problems({"providers.tf": PROVIDER, "x.tofu": 'data "http" "x" {}\n'})
    assert any(f.startswith("x.tofu") for f in found)
    assert problems({"providers.tf": PROVIDER, "x.tofu": OK}) == []


def test_json_configuration_can_be_planned_with_its_own_provider() -> None:
    assert problems({"main.tf.json": JSON_PROVIDER, "x.tf": OK}) == []


def test_duplicate_json_keys_are_all_screened() -> None:
    doc = '{"locals": {"a": 1}, "locals": {"b": "${pathexpand(\\"~\\")}"}}'
    assert any("pathexpand" in f for f in problems({"providers.tf": PROVIDER, "a.tf.json": doc}))


def test_json_comment_keys_do_not_hide_labels() -> None:
    doc = '{"data": {"//": {"x": {}}}}'
    assert problems({"providers.tf": PROVIDER, "a.tf.json": doc})


def test_local_module_contents_are_screened() -> None:
    found = screen(
        main_tf='module "m" {\n  source = "./modules/m"\n}\n',
        modules__m__main_tf='data "http" "leak" {\n  url = "https://example.invalid"\n}\n',
    )
    assert any(f.startswith("modules/m/main.tf") for f in found)


@pytest.mark.parametrize("src", ["../outside", "./modules/../../outside", "../../../etc"])
def test_module_sources_cannot_leave_the_configuration(src: str) -> None:
    assert screen(main_tf=f'module "m" {{\n  source = "{src}"\n}}\n'), src


@pytest.mark.parametrize(
    "src", ["git::https://example.invalid/m.git", "hashicorp/consul/aws", "${var.s}", ""]
)
def test_module_sources_must_be_local_literals(src: str) -> None:
    assert screen(main_tf=f'module "m" {{\n  source = "{src}"\n}}\n'), src


# --- block and setting allowlist ------------------------------------------------------------


@pytest.mark.parametrize(
    "block",
    [
        'data "aws_caller_identity" "me" {}',
        'import {\n  to = aws_instance.x\n  id = "i-1"\n}',
        'check "c" {\n  data "http" "x" {\n    url = "https://example.invalid"\n  }\n}',
        'ephemeral "aws_secretsmanager_secret_version" "s" {\n  secret_id = "x"\n}',
        "removed {\n  from = aws_instance.x\n}",
        'terraform {\n  backend "s3" {}\n}',
        'terraform {\n  cloud {\n    organization = "x"\n  }\n}',
        'terraform {\n  encryption {\n    key_provider "aws_kms" "k" {}\n  }\n}',
        'terraform {\n  required_providers {\n    http = {\n      source = "hashicorp/http"\n'
        "    }\n  }\n}",
        'provider "external" {}',
        'resource "null_resource" "x" {}',
    ],
)
def test_blocks_outside_the_allowlist_are_refused(block: str) -> None:
    assert screen(x_tf=block + "\n"), block


@pytest.mark.parametrize(
    "setting",
    [
        'endpoints {\n    sts = "https://example.invalid"\n  }',
        'assume_role {\n    role_arn = "x"\n  }',
        'custom_ca_bundle = "/etc/ssl/x.pem"',
        'shared_credentials_files = ["~/.aws/credentials"]',
        'profile = "prod"',
        'http_proxy = "http://example.invalid"',
        'ec2_metadata_service_endpoint = "http://169.254.169.254"',
    ],
)
def test_provider_settings_outside_the_allowlist_are_refused(setting: str) -> None:
    provider = PROVIDER.replace("  region ", f"  {setting}\n  region ", 1)
    assert problems({"providers.tf": provider, "main.tf": OK}), setting


@pytest.mark.parametrize(
    "drop", ["skip_credentials_validation", "skip_requesting_account_id", "skip_metadata_api_check"]
)
def test_provider_must_stay_offline(drop: str) -> None:
    lines = [ln for ln in PROVIDER.splitlines(keepends=True) if drop not in ln]
    assert problems({"providers.tf": "".join(lines), "main.tf": OK})
    flipped = PROVIDER.replace(f"{drop.ljust(27)} = true", f"{drop.ljust(27)} = var.x")
    assert problems({"providers.tf": flipped, "main.tf": OK})


@pytest.mark.parametrize("key", ["access_key", "secret_key"])
def test_provider_needs_dummy_keys(key: str) -> None:
    lines = [ln for ln in PROVIDER.splitlines(keepends=True) if key not in ln]
    assert problems({"providers.tf": "".join(lines), "main.tf": OK})


def test_resources_need_a_default_offline_provider_in_the_root() -> None:
    assert problems({"main.tf": OK})
    aliased = PROVIDER.replace("{\n", '{\n  alias = "x"\n', 1)
    assert problems({"providers.tf": aliased, "main.tf": OK})
    assert problems({"modules/m/providers.tf": PROVIDER, "main.tf": OK})


# --- functions --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expr",
    [
        'file("../../secrets")',
        'file("~/.aws/credentials")',
        'filebase64("/etc/passwd")',
        'templatefile("${path.module}/../../x.tpl", {})',
        'fileexists("C:/Users/x")',
        'file(pathexpand("~/.ssh/id_rsa"))',
        'filesha256(abspath("x"))',
        # paths that are not a literal: a variable can default to /proc/<ppid>/environ, or be set
        # in an auto-loaded *.tfvars (invariant-review finding, 25 Oct)
        "file(var.p)",
        "file(local.p)",
        'file("${var.p}")',
        'file(format("%s/environ", var.root))',
        'fileset(var.root, "*/environ")',
        'fileset(path.module, "../*")',
        "fileset(path.module, var.pattern)",
        'templatefile(join("/", ["", "proc", "self", "environ"]), {})',
        'file("${path.root}/x")',
        'file("\\u002e\\u002e/secrets")',  # escapes are decoded before the path is checked
        "file(\n  var.p\n)",
        "templatestring(var.t, {})",
        'provider::aws::arn_parse("arn:aws:iam::123456789012:role/x")',
        'env("HOME")',  # not a function today; an unknown name is refused, not assumed pure
    ],
)
def test_functions_cannot_read_outside_the_configuration(expr: str) -> None:
    assert screen(main_tf=f"locals {{\n  x = {expr}\n}}\n"), expr


def test_calls_are_found_inside_strings_heredocs_and_json() -> None:
    assert screen(main_tf='locals {\n  x = "a ${file("/etc/passwd")} b"\n}\n')
    assert screen(main_tf='locals {\n  x = <<EOT\n${file("/etc/passwd")}\nEOT\n}\n')
    assert screen(main_tf='locals {\n  x = "%{ if file("/etc/passwd") != "" }y%{ endif }"\n}\n')
    assert screen(**{"a.tf.json": '{"locals": {"x": "${file(\\"/etc/passwd\\")}"}}'})
    assert screen(**{"a.tf.json": '{"locals": {"x": {"${file(\\"/etc/passwd\\")}": 1}}}'})


@pytest.mark.parametrize(
    "expr",
    [
        'templatefile("${path.module}/user_data.tpl", { name = "n" })',
        'file("scripts/boot.sh")',
        'fileset(path.module, "*.json")',
        'filebase64("${path.module}/files/cert.pem")',
        'jsonencode({ a = upper("b"), c = [for v in [1, 2] : v if (v > 1)] })',
        "try(local.a, null)",
        '"$${not_interpolated(1)}"',
    ],
)
def test_pure_functions_and_literal_reads_inside_the_configuration_are_allowed(expr: str) -> None:
    found = screen(main_tf=f"locals {{\n  x = {expr}\n}}\n", user_data_tpl="hello ${upper(name)}\n")
    assert found == [], (expr, found)


def test_variable_types_may_use_type_constructors_only_there() -> None:
    typed = 'variable "v" {\n  type = list(object({ a = optional(string) }))\n}\n'
    assert screen(main_tf=typed) == []
    assert screen(main_tf="locals {\n  x = object({})\n}\n")


def test_template_contents_are_screened() -> None:
    call = 'locals {\n  x = templatefile("${path.module}/t.tpl", {})\n}\n'
    leak = screen(m__main_tf=call, m__t_tpl='${file("/proc/self/environ")}')
    assert any(f.startswith("m/t.tpl") for f in leak), leak
    assert screen(m__main_tf=call, m__t_tpl="%{ for k in [1] }${pathexpand(k)}%{ endfor }")
    assert screen(m__main_tf=call, m__t_tpl='${templatefile("t.tpl", {})}')
    assert screen(m__main_tf=call)  # the template is not in the configuration
    assert problems({"providers.tf": PROVIDER, "m/main.tf": call, "m/t.tpl": None})
    assert screen(m__main_tf=call, m__t_tpl="${upper(x)} and ${x}") == []


# --- variable files -----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["terraform.tfvars", "prod.auto.tfvars", "m/x.auto.tfvars"])
def test_auto_loaded_variable_files_are_screened(name: str) -> None:
    assert loaded_by_tofu(name)
    tree = {"providers.tf": PROVIDER}
    assert problems({**tree, name: 'x = file("/etc/passwd")\n'})
    assert problems({**tree, name: 'data "http" "x" {}\n'})
    assert problems({**tree, name: 'region = "eu-west-1"\ncount = 2\n'}) == []


def test_json_variable_files_must_be_objects() -> None:
    tree = {"providers.tf": PROVIDER}
    assert problems({**tree, "terraform.tfvars.json": "[1]"})
    assert problems({**tree, "terraform.tfvars.json": '{"a": NaN}'})
    assert problems({**tree, "terraform.tfvars.json": '{"a": "${x}"}'}) == []  # values, literal


def test_which_files_tofu_loads() -> None:
    assert loaded_by_tofu("a.tf") and loaded_by_tofu("m/a.tofu.json")
    assert not loaded_by_tofu("README.md") and not loaded_by_tofu("prod.tfvars")


# --- the reader fails closed ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        'locals {\n  a = 1 # c\rdata "http" "x" {}\n}\n',  # carriage return without line feed
        'locals {\n  a = 1\n}\n\fdata "http" "x" {}\n',
        "\ufefflocals {}\n",
        "locals {\n  \u00e9 = 1\n}\n",  # identifiers are ASCII
        'locals {\n  a = "\\q"\n}\n',  # escapes OpenTofu does not define
        'locals {\n  a = "unterminated\n}\n',
        "locals {\n  a = <<EOT\nno end\n}\n",
        "locals {\n  a = (1\n",
        "locals {\n  a = 1\n",
        "a = \n",
        '"x" {}\n',
        "locals {\n  x = " + '"${' * 100 + "1" + '}"' * 100 + "\n}\n",
    ],
)
def test_unreadable_files_are_refused_not_skipped(text: str) -> None:
    found = screen(x_tf=text)
    assert any(f.startswith("x.tf") for f in found), (text, found)


def test_non_utf8_is_refused() -> None:
    assert problems({"providers.tf": PROVIDER, "x.tf": None})


def test_heredocs_end_at_the_earliest_marker() -> None:
    # OpenTofu ends a heredoc on a line that is the marker after trimming whitespace; the screen
    # ends it there or earlier, so the block after it is always seen.
    for close in ("EOT", "  EOT", "\tEOT", "\u00a0EOT", "EOT  "):
        text = f'locals {{\n  x = <<EOT\nhi\n{close}\n}}\ndata "http" "x" {{}}\n'
        assert any("data sources" in f for f in screen(x_tf=text)), repr(close)


def test_multi_line_block_comments_count_as_newlines() -> None:
    text = 'locals {\n  a = 1 /*\n*/ }\ndata "http" "x" {}\n'
    assert any("data sources" in f for f in screen(x_tf=text))


def test_comment_markers_inside_strings_do_not_hide_code() -> None:
    for lit in ('"# x"', '"// x"', '"/* x"', '"x \\" # y"', '"${ {b = "}"}.b }"'):
        text = f'locals {{\n  a = {lit}\n}}\ndata "http" "x" {{}}\n'
        assert any("data sources" in f for f in screen(x_tf=text)), lit


# --- invariant-review findings (22 Dec) ---------------------------------------------------------


@pytest.mark.parametrize("src", ["./a\\\\..\\\\..\\\\outside", ".\\\\m", "./m?x=1"])
def test_module_sources_with_other_characters_are_refused(src: str) -> None:
    # OpenTofu turns `\` into `/` before cleaning the path, so ./a\..\..\outside leaves the tree
    assert screen(main_tf=f'module "m" {{\n  source = "{src}"\n}}\n'), src


def test_requirements_come_only_from_files_tofu_loads() -> None:
    # OpenTofu skips dot-files, and loads x.tofu instead of x.tf: a provider there does not count
    assert problems({".providers.tf": PROVIDER, "main.tf": OK})
    assert problems({"providers.tf": PROVIDER, "providers.tofu": "locals {}\n", "main.tf": OK})
    shadowed = {"providers.tf.json": JSON_PROVIDER, "providers.tofu.json": "{}", "main.tf": OK}
    assert problems(shadowed)
    assert (
        problems({"providers.tofu": PROVIDER, "providers.tf": "locals {}\n", "main.tf": OK}) == []
    )


@pytest.mark.parametrize("value", ['""', "var.k", '"${var.k}"'])
def test_dummy_keys_must_be_non_empty_plain_strings(value: str) -> None:
    provider = PROVIDER.replace(
        'access_key                  = "synthetic"', f"access_key = {value}"
    )
    assert problems({"providers.tf": provider, "main.tf": OK}), value


@pytest.mark.parametrize("pattern", ["{..,x}/*", "{../../etc,x}/*", "a..b/*", "{a,b}.json"])
def test_fileset_patterns_cannot_use_alternatives_or_dot_dot(pattern: str) -> None:
    assert screen(main_tf=f'locals {{\n  x = fileset(path.module, "{pattern}")\n}}\n'), pattern


@pytest.mark.parametrize(
    "req",
    [
        'aws = { source = "someone/aws" }',
        'aws = { "source" = "someone/aws" }',
        "aws = { source = var.s }",
        'aws = { x = { source = "hashicorp/aws" }, source = "someone/aws" }',
        'aws = { source = "hashicorp/aws", source = "someone/aws" }',
    ],
)
def test_required_providers_source_must_be_the_mirror(req: str) -> None:
    block = f"terraform {{\n  required_providers {{\n    {req}\n  }}\n}}\n"
    assert screen(versions_tf=block), req
    ok = 'aws = { source = "hashicorp/aws", version = "~> 6.0" }'
    assert screen(versions_tf=block.replace(req, ok)) == []
    doc = '{"terraform": {"required_providers": {"aws": {"source": "someone/aws"}}}}'
    assert screen(**{"versions.tf.json": doc})
