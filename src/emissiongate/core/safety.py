"""Static safety screen for configuration from a pull request before it is planned (GATE §6,
THREAT_MODEL B1, ADR-0023).

Untrusted configuration is planned only if every file OpenTofu loads passes an allowlist: the
block types, settings and functions below, and nothing else. Anything that could reach a network or
read outside the configuration at plan time is refused. That includes data sources, non-local
modules, remote backends, providers other than the vetted AWS mirror, AWS provider settings that
contact AWS or read local files, provider-defined functions, and file functions whose path the
screen cannot see. A refusal makes the PR "not evaluated", never a plan.

Files are read by `core/hclparse.py`, which fails closed: a file it cannot read with certainty is
refused, not skipped.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Mapping

from emissiongate.core import hclparse as hp

CONFIG = (".tf", ".tf.json", ".tofu", ".tofu.json")
VAR_FILES = ("terraform.tfvars", "terraform.tfvars.json")
AUTO_VAR_FILES = (".auto.tfvars", ".auto.tfvars.json")

TOP_LEVEL = frozenset(
    {"terraform", "provider", "variable", "locals", "output", "resource", "module", "moved"}
)
TERRAFORM_SETTINGS = frozenset({"required_version", "required_providers"})
PROVIDERS = frozenset({"aws"})
PROVIDER_SETTINGS = frozenset(
    {
        "region",
        "alias",
        "access_key",
        "secret_key",
        "skip_credentials_validation",
        "skip_requesting_account_id",
        "skip_metadata_api_check",
        "skip_region_validation",
        "default_tags",
        "ignore_tags",
    }
)
# Without these the AWS provider calls STS or the instance metadata service while planning.
OFFLINE_FLAGS = (
    "skip_credentials_validation",
    "skip_requesting_account_id",
    "skip_metadata_api_check",
)
# Without static (dummy) keys it searches the runner for credentials: environment, ~/.aws, metadata.
STATIC_KEYS = ("access_key", "secret_key")
RESOURCE_TYPES = re.compile(r"aws_[a-z0-9_]+|terraform_data")

# OpenTofu 1.8 built-in functions that read nothing outside their arguments. Everything else is
# refused: abspath, pathexpand, templatestring, provider-defined functions and future additions.
FUNCTIONS = frozenset(
    """
    abs alltrue anytrue base64decode base64encode base64gzip base64sha256 base64sha512 basename
    bcrypt can ceil chomp chunklist cidrcontains cidrhost cidrnetmask cidrsubnet cidrsubnets
    coalesce coalescelist compact concat contains csvdecode dirname distinct element endswith
    flatten floor format formatdate formatlist indent index issensitive join jsondecode
    jsonencode keys length log lookup lower matchkeys max md5 merge min nonsensitive one
    parseint plantimestamp pow range regex regexall replace reverse rsadecrypt sensitive
    setintersection setproduct setsubtract setunion sha1 sha256 sha512 signum slice sort split
    startswith strcontains strrev substr sum textdecodebase64 textencodebase64 timeadd timecmp
    timestamp title tobool tolist tomap tonumber toset tostring transpose trim trimprefix
    trimspace trimsuffix try upper urldecode urlencode uuid uuidv5 values yamldecode yamlencode
    zipmap
    """.split()  # noqa: SIM905 - a word list reads better here
)
# These read files. Their path must be visible to the screen and stay inside the configuration.
FILE_FUNCTIONS = frozenset(
    """
    file filebase64 filebase64sha256 filebase64sha512 fileexists filemd5 filesha1 filesha256
    filesha512 fileset templatefile
    """.split()  # noqa: SIM905 - a word list reads better here
)
TYPE_CONSTRUCTORS = frozenset({"list", "map", "set", "object", "tuple", "optional"})
SAFE_PATH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
SAFE_PATTERN = re.compile(r"[A-Za-z0-9_*?\[\]][A-Za-z0-9_*?\[\]./-]*")  # no {a,b}
# OpenTofu turns `\` into `/` before cleaning a local module path; only plain characters pass.
MODULE_SOURCE = re.compile(r"\.\.?/[A-Za-z0-9_./-]*")
# `hashicorp/aws` is the only provider in the mirror; another source fails init, but say so here.
AWS_SOURCES = frozenset(
    {"hashicorp/aws", "registry.opentofu.org/hashicorp/aws", "registry.terraform.io/hashicorp/aws"}
)
OUTSIDE = "reads a file outside the configuration at plan time"
DATA_SOURCE = "data sources are not planned (they can call out at plan time)"
# Written by the gate into the root of each planned tree (ADR-0024); a PR may not use the name.
OVERRIDE_FILE = "emissiongate_offline_override.tf"
OVERRIDE_STEM = OVERRIDE_FILE.removesuffix(".tf")
ALIAS = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")  # OpenTofu's own rule; also safe to render
DUMMY_KEY = "emissiongate-offline"  # not a credential: AWS is never contacted


def is_var_file(name: str) -> bool:
    """Variable files OpenTofu loads without being asked (values only)."""
    base = posixpath.basename(name)
    return base in VAR_FILES or base.endswith(AUTO_VAR_FILES)


def loaded_by_tofu(name: str) -> bool:
    """Files OpenTofu reads when planning: configuration and auto-loaded variable files."""
    return name.endswith(CONFIG) or is_var_file(name)


def _provider_source(req: hp.Item) -> str | None:
    """`source` of a `required_providers` entry: None if absent, "?" if not a plain string."""
    if req.body is not None:  # JSON
        sub = next((s for s in req.body if s.name == "source"), None)
        return None if sub is None else (hp.literal(sub.expr) or "?")
    toks = [t for t in req.expr if t.kind != "newline"]
    found: list[str] = []
    depth = 0
    for i, tok in enumerate(toks):
        if tok.kind == "op" and tok.value in "([{":
            depth += 1
        elif tok.kind == "op" and tok.value in ")]}":
            depth -= 1
        key = tok.value if tok.kind == "ident" else hp.literal((tok,))
        if key == "source" and i + 2 < len(toks) and toks[i + 1].value in ("=", ":"):
            # only the object's own key counts; a nested or repeated one is not trusted
            found.append(hp.literal((toks[i + 2],)) or "?" if depth == 1 else "?")
    if not found:
        return None
    return found[0] if len(found) == 1 else "?"


def _ignored_by_tofu(name: str, names: set[str]) -> bool:
    """OpenTofu skips dot-files (and editor backups), and loads `x.tofu` instead of `x.tf` (and
    `x.tofu.json` instead of `x.tf.json`) in the same directory. Such files are still screened for
    what they contain, but nothing the screen requires may come from them."""
    base = posixpath.basename(name)
    if base.startswith(".") or base.endswith("~") or (base.startswith("#") and base.endswith("#")):
        return True
    for tf, tofu in ((".tf.json", ".tofu.json"), (".tf", ".tofu")):
        if name.endswith(tf):
            return name[: -len(tf)] + tofu in names
    return False


def _mentions(item: hp.Item, key: str) -> bool:
    """Whether `key` appears anywhere in an item, as a JSON key or as a token of its value."""
    if item.body is not None and any(sub.name == key for sub in item.body):
        return True
    return any((t.kind == "ident" and t.value == key) or hp.literal((t,)) == key for t in item.expr)


def _escapes(base_dir: str, rel: str) -> bool:
    joined = posixpath.normpath(posixpath.join(base_dir, rel))
    return joined == ".." or joined.startswith("../") or posixpath.isabs(joined)


def _inside(rel: str, pattern: re.Pattern[str] = SAFE_PATH) -> bool:
    return bool(pattern.fullmatch(rel)) and ".." not in rel.split("/")


class _Screen:
    def __init__(self, name: str, files: Mapping[str, str | None], root: str = "") -> None:
        self.name = name
        self.root = root  # the directory that is planned
        self.files = files
        self.found: list[str] = []
        self.default_provider = False
        self.aws_resources = False

    def problem(self, line: int, message: str, file: str | None = None) -> None:
        name = file or self.name
        self.found.append(f"{name}:{line}: {message}" if line else f"{name}: {message}")

    # --- blocks ---------------------------------------------------------------------------

    def top(self, items: tuple[hp.Item, ...]) -> None:
        for it in items:
            if it.body is None:
                self.problem(it.line, f"top-level argument {it.name!r}")
            elif it.name == "data":
                self.problem(it.line, DATA_SOURCE)
            elif it.name not in TOP_LEVEL:
                self.problem(it.line, f"{it.name!r} blocks are not in the allowlist")
            elif it.name == "terraform":
                self.terraform(it)
            elif it.name == "provider":
                self.provider(it)
            elif it.name == "module":
                self.module(it)
            elif it.name == "resource":
                self.resource(it)
            else:
                self.walk(it, types=it.name == "variable")

    def terraform(self, it: hp.Item) -> None:
        for sub in it.body or ():
            if sub.name in ("backend", "cloud"):
                self.problem(sub.line, "remote backend or cloud block")
            elif sub.name not in TERRAFORM_SETTINGS:
                self.problem(sub.line, f"terraform setting {sub.name!r} is not in the allowlist")
            elif sub.name == "required_providers":
                for req in sub.body or ():
                    if req.name not in PROVIDERS:
                        self.problem(req.line, f"provider {req.name!r} is not in the vetted mirror")
                    elif (src := _provider_source(req)) is not None and src not in AWS_SOURCES:
                        self.problem(
                            req.line, f"provider source {src!r} is not in the vetted mirror"
                        )
                    elif posixpath.dirname(self.name) == self.root and _mentions(
                        req, "configuration_aliases"
                    ):
                        # an alias with no provider block in the root gets no offline override
                        self.problem(req.line, "configuration_aliases in the root module")
            self.walk(sub)

    def provider(self, it: hp.Item) -> None:
        label = it.labels[0] if it.labels else ""
        if label not in PROVIDERS:
            self.problem(it.line, f"provider {label!r} is not in the vetted mirror")
            return
        body = it.body or ()
        names = {sub.name for sub in body}
        # In the root module the gate's generated override sets the offline settings
        # (`offline_override`, ADR-0024), so they may be left out. Elsewhere it does not reach,
        # so the block must carry them. Either way a value that undoes them is refused: override
        # files merge in name order, and no file may weaken what another one set.
        root = posixpath.dirname(self.name) == self.root
        for sub in body:
            if sub.name == "endpoints":
                self.problem(sub.line, "custom provider endpoints")
            elif sub.name not in PROVIDER_SETTINGS:
                self.problem(sub.line, f"provider setting {sub.name!r} is not in the allowlist")
            elif sub.name in OFFLINE_FLAGS and tuple(t.value for t in sub.expr) != ("true",):
                self.problem(sub.line, f"provider {label!r} may only set {sub.name} = true")
            elif sub.name in STATIC_KEYS and not hp.literal(sub.expr):
                # an empty key counts as unset, and the provider then searches for credentials
                self.problem(sub.line, f"provider {label!r} {sub.name} must be a plain string")
            elif sub.name == "alias" and not ALIAS.fullmatch(hp.literal(sub.expr) or ""):
                self.problem(sub.line, f"provider {label!r} alias must be a plain identifier")
        if not root:
            for flag in (*OFFLINE_FLAGS, *STATIC_KEYS):
                if flag not in names:
                    self.problem(it.line, f"provider {label!r} outside the root must set {flag}")
        if "alias" not in names and root:
            self.default_provider = True
        self.walk(it)

    def module(self, it: hp.Item) -> None:
        source = next((sub for sub in it.body or () if sub.name == "source"), None)
        src = hp.literal(source.expr) if source is not None else None
        if src is None or not src.startswith(("./", "../")):
            self.problem(it.line, "non-local module source")
        elif not MODULE_SOURCE.fullmatch(src):
            self.problem(it.line, "module source has characters the screen does not accept")
        elif _escapes(posixpath.dirname(self.name), src):
            self.problem(it.line, "module source outside the configuration")
        self.walk(it)

    def resource(self, it: hp.Item) -> None:
        kind = it.labels[0] if it.labels else ""
        if not RESOURCE_TYPES.fullmatch(kind):
            self.problem(it.line, f"resource type {kind!r} needs a provider outside the mirror")
        self.aws_resources = True
        self.walk(it)

    def walk(self, it: hp.Item, types: bool = False) -> None:
        """Check every expression in `it`, nested blocks included."""
        if it.expr:  # JSON values carry every nested string here, so the body is not walked
            self.expression(it.expr, types=types and it.name == "type")
            return
        for sub in it.body or ():
            self.walk(sub, types=types)

    # --- expressions ----------------------------------------------------------------------

    def expression(self, tokens: tuple[hp.Token, ...], types: bool = False) -> None:
        for call in hp.calls(tokens):
            if call.namespaced:
                self.problem(call.line, f"provider-defined function {call.name}() is not allowed")
            elif call.name in FILE_FUNCTIONS:
                self.file_call(call)
            elif call.name not in FUNCTIONS and not (types and call.name in TYPE_CONSTRUCTORS):
                self.problem(call.line, f"function {call.name}() is not in the allowlist")

    def file_call(self, call: hp.Call, template: str | None = None) -> None:
        """A file function; `template` names the template file the call is in, if any."""
        where = hp.path_argument(call.args[0]) if call.args else None
        if where is None:
            self.problem(call.line, f"{OUTSIDE} ({call.name} path is not a literal)", template)
            return
        base, rel = where
        if template is not None and base == "module":  # path.module is not defined in templates
            self.problem(call.line, f"{OUTSIDE} ({call.name})", template)
            return
        if call.name == "fileset":
            pattern = hp.literal(call.args[1]) if len(call.args) > 1 else None
            if (
                (rel and not _inside(rel))
                or pattern is None
                or ".." in pattern
                or not _inside(pattern, SAFE_PATTERN)
            ):
                self.problem(call.line, f"{OUTSIDE} (fileset)", template)
            return
        if not rel or not _inside(rel):
            self.problem(call.line, f"{OUTSIDE} ({call.name})", template)
            return
        if call.name == "templatefile":
            if template is not None:
                self.problem(call.line, "templatefile() inside a template", template)
                return
            folder = posixpath.dirname(self.name) if base == "module" else self.root
            self.template(call.line, folder, rel)

    def template(self, line: int, base_dir: str, rel: str) -> None:
        """A template is evaluated with every function available, so its calls are screened."""
        path = posixpath.normpath(posixpath.join(base_dir, rel))
        text = self.files.get(path)
        if text is None:
            self.problem(line, f"template {path} is not readable text in the configuration")
            return
        try:
            parts = hp.parse_template(text)
        except hp.HCLSyntaxError as exc:
            self.problem(line, f"template {path} cannot be screened ({exc})")
            return
        for call in (c for p in parts for c in hp.calls(p.tokens)):
            if call.name in FILE_FUNCTIONS:
                self.file_call(call, template=path)
            elif call.namespaced or call.name not in FUNCTIONS:
                self.problem(call.line, f"function {call.name}() is not allowed", path)


def _var_file(name: str, text: str) -> list[str]:
    if name.endswith(".json"):
        if hp.is_object(hp.load_json(text)):
            return []
        return [f"{name}: a variable file must be a JSON object"]
    out = []
    for it in hp.parse_native(text):
        if it.body is not None:
            out.append(f"{name}:{it.line}: blocks are not allowed in a variable file")
        elif hp.calls(it.expr):
            out.append(f"{name}:{it.line}: function calls are not allowed in a variable file")
    return out


def problems(
    files: Mapping[str, str | None],
    root: str = "",
    dirs: Collection[str] | None = None,
    var_files: Collection[str] = (),
) -> list[str]:
    """Problems found in a tree ({posix path relative to the top: text, or None if the file is
    not UTF-8 text}); [] means plannable. Only files OpenTofu loads are screened; the others are
    there for `templatefile()`.

    `root` is the directory to plan, and `dirs` every directory that plan loads
    (`core/projects.used`); without it, the whole tree is screened. `var_files` are given by name.
    """
    out: list[str] = []
    default_provider = aws_resources = False
    if dirs is not None:
        there = {posixpath.dirname(n) for n in files if n.endswith(CONFIG)}
        # On Windows and macOS `./Net` finds `net`, whose files would then not have been screened.
        out += [f"{d or '.'}: there is no such module directory" for d in sorted({*dirs} - there)]
        extra = set(var_files)
        out += [f"{n}: there is no such variable file" for n in sorted(extra - set(files))]
        files_in = {n for n in files if posixpath.dirname(n) in dirs or n in extra}
    else:
        extra, files_in = set(var_files), set(files)
    names = files_in
    for name in sorted(names):
        parts = {part.lower() for part in name.split("/")}
        if any(OVERRIDE_STEM + ext in parts for ext in CONFIG):
            out.append(f"{name}: the file name is reserved for the gate's offline override")
    for name in sorted(n for n in files_in if loaded_by_tofu(n) or n in extra):
        text = files[name]
        if text is None:
            out.append(f"{name}: not UTF-8 text, or too large to screen")
            continue
        try:
            if is_var_file(name) or name in extra:
                out.extend(_var_file(name, text))
                continue
            items = hp.parse_json(text) if name.endswith(".json") else hp.parse_native(text)
        except hp.HCLSyntaxError as exc:
            out.append(f"{name}: cannot be screened ({exc})")
            continue
        screen = _Screen(name, files, root)
        screen.top(items)
        out.extend(screen.found)
        default_provider |= screen.default_provider and not _ignored_by_tofu(name, names)
        aws_resources |= screen.aws_resources
    if aws_resources and not default_provider:
        out.append('providers: the root module has no default provider "aws" block')
    return out


def offline_override(files: Mapping[str, str | None], root: str = "") -> str:
    """The override file the gate writes into the root before planning (ADR-0024).

    It sets dummy keys and the offline `skip_*` flags on the default `provider "aws"` and on each
    alias declared in the root, so a configuration written for real AWS plans without contacting
    it. Call it only on a tree `problems()` passed: every root alias is then a plain string, and
    no file sets a value that would undo these. It never sets a region: that comes from the
    configuration, and the carbon figure depends on it.
    """
    names = set(files)
    aliases: set[str | None] = set()
    for name in sorted(names):
        text = files[name]
        if posixpath.dirname(name) != root or not name.endswith(CONFIG) or text is None:
            continue
        if _ignored_by_tofu(name, names):
            continue
        items = hp.parse_json(text) if name.endswith(".json") else hp.parse_native(text)
        for it in items:
            if it.name != "provider" or it.labels[:1] != ("aws",):
                continue
            alias = next((sub for sub in it.body or () if sub.name == "alias"), None)
            value = hp.literal(alias.expr) if alias is not None else None
            if value is not None and not ALIAS.fullmatch(value):
                raise ValueError(f"{name}: alias {value!r} was not screened")
            aliases.add(value)
    blocks = []
    for alias in sorted(aliases, key=lambda a: (a is not None, a or "")):
        pairs = [("alias", f'"{alias}"')] if alias is not None else []
        pairs += [(key, f'"{DUMMY_KEY}"') for key in STATIC_KEYS]
        pairs += [(flag, "true") for flag in OFFLINE_FLAGS]
        width = max(
            len(k) for k, _ in pairs
        )  # `tofu fmt` aligns the `=` (suggestion checks run it)
        lines = [f"  {k.ljust(width)} = {v}" for k, v in pairs]
        blocks.append('provider "aws" {\n' + "\n".join(lines) + "\n}\n")
    head = "# Generated by EmissionGate for offline planning (ADR-0024). Not part of the PR.\n"
    return head + "\n".join(blocks)
