from emissiongate.core.safety import problems

PROVIDER = (
    'provider "aws" {\n  region = "eu-west-1"\n  access_key = "s"\n  secret_key = "s"\n'
    "  skip_credentials_validation = true\n  skip_requesting_account_id = true\n"
    "  skip_metadata_api_check = true\n}\n"
)


def test_clean_estate_passes() -> None:
    resource = 'resource "aws_instance" "x" {\n  ami = "ami-1"\n}\n'
    assert problems({"p.tf": PROVIDER, "a.tf": resource}) == []


def test_data_sources_modules_endpoints_and_backends_are_refused() -> None:
    files = {
        "d.tf": 'data "http" "leak" {\n  url = "https://example.invalid"\n}\n',
        "m.tf": 'module "m" {\n  source = "git::https://example.invalid/m.git"\n}\n',
        "p.tf": PROVIDER.replace("{\n", '{\n  endpoints {\n    sts = "https://x"\n  }\n', 1),
        "b.tf": 'terraform {\n  backend "s3" {}\n}\n',
        "x.tf": 'provider "external" {}\n',
        "f.tf": 'locals {\n  e = file("/proc/self/environ")\n}\n',
    }
    found = problems(files)
    for name in files:
        assert any(f.startswith(name) for f in found), name


def test_local_modules_are_allowed() -> None:
    assert problems({"m.tf": 'module "m" {\n  source = "./modules/m"\n}\n'}) == []


def test_problems_name_file_and_line() -> None:
    found = problems({"p.tf": PROVIDER, "a.tf": 'locals {}\n\ndata "http" "x" {}\n'})
    assert found == ["a.tf:3: data sources are not planned (they can call out at plan time)"]
