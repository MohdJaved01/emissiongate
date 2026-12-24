"""A small, fail-closed reader for OpenTofu configuration, native and JSON syntax (ADR-0023).

It serves the safety screen (`core/safety.py`). It recovers the block structure, every expression's
tokens and every function call, and nothing more: it never evaluates an expression. On input it
cannot read with certainty it raises `HCLSyntaxError`, which the screen turns into "not evaluated".

Where this reader and OpenTofu's parser could disagree, it errs towards seeing *more* code, so a
construct can be screened twice but never hidden:

- a heredoc ends at the first line that is its marker with optional whitespace around it;
- a block comment that spans lines counts as a newline;
- a newline between a function name and its `(` still makes a call;
- identifiers are ASCII; a carriage return without a line feed, other control characters, Unicode
  line separators and a byte-order mark are refused, outside strings and inside them.

`tests/security/test_hcl_differential.py` checks these choices against the real `tofu` binary.
Standard library only (core/AGENTS.md).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

MAX_CHARS = 1_000_000
MAX_DEPTH = 64
KEYWORDS = frozenset({"for", "in", "if"})
OPS3 = ("...",)
OPS2 = ("==", "!=", "<=", ">=", "&&", "||", "=>", "::")
OPS1 = frozenset("+-*/%!<>=?:.,()[]{}~")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
HEREDOC = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)\n")
# Characters refused anywhere in a file: OpenTofu may read them as line breaks or ignore them
# where this reader does not, so a file containing them is not screened.
REFUSED_CHARS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\ufeff]")
# Blocks whose labels JSON syntax spells as nested object keys.
JSON_LABELS = {
    "resource": 2,
    "data": 2,
    "ephemeral": 2,
    "provider": 1,
    "module": 1,
    "variable": 1,
    "output": 1,
    "check": 1,
}


class HCLSyntaxError(ValueError):
    """The file cannot be read with certainty; the screen refuses it."""

    def __init__(self, line: int, message: str) -> None:
        super().__init__(f"line {line}: {message}" if line else message)
        self.line = line


@dataclass(frozen=True)
class Part:
    """One piece of a string template: literal text, or the tokens of `${...}` / `%{...}`."""

    text: str | None = None
    tokens: tuple[Token, ...] = ()


@dataclass(frozen=True)
class Token:
    kind: str  # "ident" | "number" | "op" | "newline" | "template"
    value: str
    line: int
    parts: tuple[Part, ...] = ()
    # Where it is in the text, with each line ending counted as one character. Only for tokens that
    # are not inside a string, and only for `core/hcl.py`, which edits there.
    start: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)


@dataclass(frozen=True)
class Item:
    """An argument (`expr` set) or a block (`body` set). JSON object values set both."""

    name: str
    line: int
    labels: tuple[str, ...] = ()
    body: tuple[Item, ...] | None = None
    expr: tuple[Token, ...] = ()
    end: int = 0  # line of a block's closing brace, in native syntax


@dataclass(frozen=True)
class Call:
    name: str
    line: int
    args: tuple[tuple[Token, ...], ...]
    namespaced: bool = False


def _prepare(text: str) -> str:
    if len(text) > MAX_CHARS:
        raise HCLSyntaxError(0, f"file is larger than {MAX_CHARS} characters")
    text = text.replace("\r\n", "\n")
    bad = REFUSED_CHARS.search(text)
    if bad:
        line = text.count("\n", 0, bad.start()) + 1
        raise HCLSyntaxError(line, f"character U+{ord(bad.group()):04X} is not screened")
    return text


class _Lexer:
    def __init__(self, src: str, line: int = 1) -> None:
        self.s = src
        self.i = 0
        self.line = line

    def error(self, message: str) -> HCLSyntaxError:
        return HCLSyntaxError(self.line, message)

    def tokens(self, depth: int = 0, interpolation: bool = False) -> list[Token]:
        """Tokens to the end of input or, inside `${`/`%{`, to the matching `}` (consumed)."""
        if depth > MAX_DEPTH:
            raise self.error("nested too deeply")
        s, out, braces = self.s, [], 0
        while True:
            if self.i >= len(s):
                if interpolation:
                    raise self.error("unterminated interpolation")
                return out
            c, start = s[self.i], self.i
            if c in " \t":
                self.i += 1
            elif c == "\n":
                out.append(Token("newline", "\n", self.line))
                self.line += 1
                self.i += 1
            elif c == "#" or s.startswith("//", self.i):
                end = s.find("\n", self.i)
                self.i = len(s) if end < 0 else end
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    raise self.error("unterminated comment")
                lines = s.count("\n", self.i, end)
                self.i = end + 2
                if lines:
                    self.line += lines
                    out.append(Token("newline", "\n", self.line))
            elif c == '"':
                out.append(self._quoted(depth))
            elif s.startswith("<<", self.i):
                out.append(self._heredoc(depth))
                out.append(Token("newline", "\n", self.line - 1))
            elif m := NUMBER.match(s, self.i):
                out.append(Token("number", m.group(), self.line, start=start, end=m.end()))
                self.i = m.end()
            elif m := IDENT.match(s, self.i):
                out.append(Token("ident", m.group(), self.line, start=start, end=m.end()))
                self.i = m.end()
            elif op := next((o for o in OPS3 + OPS2 if s.startswith(o, self.i)), None):
                self.i += len(op)
                out.append(Token("op", op, self.line, start=start, end=self.i))
            elif c in OPS1:
                self.i += 1
                if c == "{":
                    braces += 1
                elif c == "}":
                    if interpolation and braces == 0:
                        return out
                    braces -= 1
                out.append(Token("op", c, self.line, start=start, end=self.i))
            else:
                raise self.error(f"unexpected character {c!r}")

    def template(self, depth: int, quoted: bool) -> tuple[Part, ...]:
        """A string template. Quoted: escapes, ends at `"`, no newlines. Else: to end of input."""
        s, parts, buf = self.s, [], []

        def flush() -> None:
            if buf:
                parts.append(Part(text="".join(buf)))
                buf.clear()

        while True:
            if self.i >= len(s):
                if quoted:
                    raise self.error("unterminated string")
                flush()
                return tuple(parts)
            c = s[self.i]
            if quoted and c == '"':
                self.i += 1
                flush()
                return tuple(parts)
            if quoted and c == "\n":
                raise self.error("newline in a quoted string")
            if quoted and c == "\\":
                buf.append(self._escape())
            elif s.startswith(("$${", "%%{"), self.i):
                buf.append(s[self.i + 1 : self.i + 3])
                self.i += 3
            elif s.startswith(("${", "%{"), self.i):
                flush()
                self.i += 2
                parts.append(Part(tokens=tuple(self.tokens(depth + 1, interpolation=True))))
            else:
                if c == "\n":
                    self.line += 1
                buf.append(c)
                self.i += 1

    def _escape(self) -> str:
        s, i = self.s, self.i
        simple = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
        nxt = s[i + 1 : i + 2]
        if nxt in simple:
            self.i += 2
            return simple[nxt]
        width = {"u": 4, "U": 8}.get(nxt)
        digits = s[i + 2 : i + 2 + width] if width else ""
        if not width or not re.fullmatch(r"[0-9A-Fa-f]+", digits) or len(digits) != width:
            raise self.error(f"escape {s[i : i + 2]!r} is not screened")
        self.i += 2 + width
        try:
            return chr(int(digits, 16))
        except ValueError as exc:
            raise self.error("escape is out of range") from exc

    def _quoted(self, depth: int) -> Token:
        line, start = self.line, self.i
        self.i += 1
        parts = self.template(depth, quoted=True)
        return Token("template", '"', line, parts, start, self.i)

    def _heredoc(self, depth: int) -> Token:
        line, s, first = self.line, self.s, self.i
        m = HEREDOC.match(s, self.i)
        if not m:
            raise self.error("heredoc must be <<MARKER or <<-MARKER followed by a newline")
        marker, start = m.group(2), m.end()
        pos = start
        while True:  # the earliest line that could end it
            if pos >= len(s):
                raise self.error(f"unterminated heredoc {marker}")
            nl = s.find("\n", pos)
            end = len(s) if nl < 0 else nl
            if s[pos:end].strip() == marker:  # a superset of the whitespace Go trims
                break
            pos = end + 1
        body = _Lexer(s[start:pos], line + 1)
        parts = body.template(depth, quoted=False)
        self.line = line + 1 + s.count("\n", start, pos) + 1
        self.i = end + 1
        return Token("template", "<<", line, parts, first, end)


class _Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.t = tokens
        self.i = 0

    def peek(self) -> Token | None:
        return self.t[self.i] if self.i < len(self.t) else None

    def error(self, message: str) -> HCLSyntaxError:
        tok = self.peek() or (self.t[-1] if self.t else None)
        return HCLSyntaxError(tok.line if tok else 0, message)

    def body(self, closing: bool, depth: int) -> tuple[Item, ...]:
        if depth > MAX_DEPTH:
            raise self.error("nested too deeply")
        items: list[Item] = []
        while True:
            tok = self.peek()
            if tok is None:
                if closing:
                    raise self.error("unterminated block")
                return tuple(items)
            if tok.kind == "newline":
                self.i += 1
                continue
            if tok.kind == "op" and tok.value == "}":
                if not closing:
                    raise self.error("unexpected '}'")
                self.i += 1
                return tuple(items)
            if tok.kind != "ident":
                raise self.error(f"expected an argument or block name, found {tok.value!r}")
            self.i += 1
            nxt = self.peek()
            if nxt is not None and nxt.kind == "op" and nxt.value == "=":
                self.i += 1
                items.append(Item(tok.value, tok.line, expr=self.expr(closing)))
                continue
            labels: list[str] = []
            while (lab := self.peek()) is not None and lab.kind in ("ident", "template"):
                text = lab.value if lab.kind == "ident" else literal((lab,))
                if text is None or lab.value == "<<":
                    raise self.error("block labels must be plain strings")
                labels.append(text)
                self.i += 1
            brace = self.peek()
            if brace is None or brace.kind != "op" or brace.value != "{":
                raise self.error(f"expected '=' or '{{' after {tok.value!r}")
            self.i += 1
            body = self.body(closing=True, depth=depth + 1)
            end = self.t[self.i - 1].line
            items.append(Item(tok.value, tok.line, tuple(labels), body=body, end=end))

    def expr(self, closing: bool) -> tuple[Token, ...]:
        out: list[Token] = []
        depth = 0
        while (tok := self.peek()) is not None:
            if depth == 0 and tok.kind == "newline":
                self.i += 1
                break
            if tok.kind == "op" and tok.value in "([{":
                depth += 1
            elif tok.kind == "op" and tok.value in ")]}":
                if depth == 0:
                    if tok.value == "}" and closing:
                        break
                    raise self.error(f"unbalanced {tok.value!r}")
                depth -= 1
            out.append(tok)
            self.i += 1
        if depth:
            raise self.error("unbalanced brackets")
        if not out:
            raise self.error("missing expression")
        return tuple(out)


def parse_native(text: str) -> tuple[Item, ...]:
    """Items of a `.tf` / `.tofu` / `.tfvars` file."""
    try:
        return _Parser(_Lexer(_prepare(text)).tokens()).body(closing=False, depth=0)
    except RecursionError as exc:
        raise HCLSyntaxError(0, "nested too deeply") from exc


def parse_template(text: str) -> tuple[Part, ...]:
    """A template file as `templatefile()` reads it."""
    try:
        return _Lexer(_prepare(text)).template(0, quoted=False)
    except RecursionError as exc:
        raise HCLSyntaxError(0, "nested too deeply") from exc


class _Pairs(list):
    """A JSON object kept as its (key, value) pairs, so duplicate keys are all seen."""


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def load_json(text: str) -> object:
    """Strict JSON: no NaN or Infinity; objects as `_Pairs`, duplicates kept."""
    text = _prepare(text)
    try:
        return json.loads(text, object_pairs_hook=_Pairs, parse_constant=_no_constant)
    except (ValueError, RecursionError) as exc:
        raise HCLSyntaxError(0, f"invalid JSON ({exc})") from exc


def is_object(doc: object) -> bool:
    return isinstance(doc, _Pairs)


def _json_expr(value: object) -> tuple[Token, ...]:
    """Tokens for a JSON value: every string (keys included) is read as a template."""
    out: list[Token] = []

    def walk(v: object, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise HCLSyntaxError(0, "nested too deeply")
        if isinstance(v, str):
            out.append(Token("template", '"', 0, _Lexer(v, 0).template(0, quoted=False)))
        elif isinstance(v, bool) or v is None:
            out.append(Token("ident", {True: "true", False: "false", None: "null"}[v], 0))
        elif isinstance(v, int | float):
            out.append(Token("number", repr(v), 0))
        elif isinstance(v, _Pairs):
            for k, sub in v:
                walk(k, depth + 1)
                walk(sub, depth + 1)
                out.append(Token("op", ",", 0))
        elif isinstance(v, list):
            for sub in v:
                walk(sub, depth + 1)
                out.append(Token("op", ",", 0))

    walk(value, 0)
    return tuple(out)


def _json_body(pairs: _Pairs) -> tuple[Item, ...]:
    items: list[Item] = []
    for key, value in pairs:
        if key == "//":
            continue
        objects: list[_Pairs] = []
        if isinstance(value, _Pairs):
            objects = [value]
        elif isinstance(value, list) and value and all(isinstance(v, _Pairs) for v in value):
            objects = value
        body = tuple(i for o in objects for i in _json_body(o)) if objects else None
        items.append(Item(key, 0, body=body, expr=_json_expr(value)))
    return tuple(items)


def _json_blocks(name: str, value: object, labels_left: int, labels: tuple[str, ...]) -> list[Item]:
    if not isinstance(value, _Pairs):  # _Pairs is a list: test it first
        if isinstance(value, list):
            return [i for v in value for i in _json_blocks(name, v, labels_left, labels)]
        raise HCLSyntaxError(0, f"{name!r} must be an object")
    if labels_left:
        return [
            i
            for key, v in value  # "//" is a comment only in bodies, not among labels
            for i in _json_blocks(name, v, labels_left - 1, (*labels, key))
        ]
    return [Item(name, 0, labels, body=_json_body(value), expr=_json_expr(value))]


def parse_json(text: str) -> tuple[Item, ...]:
    """Items of a `.tf.json` / `.tofu.json` file, in the same shape as `parse_native`."""
    doc = load_json(text)
    if not is_object(doc):
        raise HCLSyntaxError(0, "the top level must be an object")
    try:
        return tuple(
            i
            for key, value in doc
            if key != "//"
            for i in _json_blocks(key, value, JSON_LABELS.get(key, 0), ())
        )
    except RecursionError as exc:
        raise HCLSyntaxError(0, "nested too deeply") from exc


def literal(tokens: tuple[Token, ...]) -> str | None:
    """The value of an expression that is one string with no interpolation, else None."""
    if len(tokens) != 1 or tokens[0].kind != "template":
        return None
    parts = tokens[0].parts
    if any(p.text is None for p in parts):
        return None
    return "".join(p.text or "" for p in parts)


PATH_MODULE = ("path", ".", "module")


def _is_path_module(tokens: tuple[Token, ...]) -> bool:
    return tuple(t.value for t in tokens if t.kind != "newline") == PATH_MODULE


def path_argument(tokens: tuple[Token, ...]) -> tuple[str, str] | None:
    """A file path the screen can see: `("root", p)` for `"p"`, `("module", p)` for
    `"${path.module}/p"`, `("module", "")` for bare `path.module`; anything else is None."""
    toks = tuple(t for t in tokens if t.kind != "newline")
    if _is_path_module(toks):
        return ("module", "")
    if len(toks) != 1 or toks[0].kind != "template":
        return None
    parts = toks[0].parts
    if parts and parts[0].text is None:
        if not _is_path_module(parts[0].tokens) or len(parts) != 2 or parts[1].text is None:
            return None
        rest = parts[1].text
        return ("module", rest[1:]) if rest.startswith("/") else None
    text = literal(toks)
    return ("root", text) if text is not None else None


def calls(tokens: tuple[Token, ...]) -> list[Call]:
    """Every function call in an expression, including inside string templates."""
    out: list[Call] = []
    _calls(tuple(t for t in tokens if t.kind != "newline"), out)
    return out


def _calls(toks: tuple[Token, ...], out: list[Call]) -> None:
    for i, tok in enumerate(toks):
        if tok.kind == "template":
            for part in tok.parts:
                if part.tokens:
                    _calls(tuple(t for t in part.tokens if t.kind != "newline"), out)
            continue
        if tok.kind != "ident" or tok.value in KEYWORDS:
            continue
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if nxt is None or nxt.kind != "op" or nxt.value != "(":
            continue
        name, j = tok.value, i
        while j >= 2 and toks[j - 1].value == "::" and toks[j - 2].kind == "ident":
            name, j = f"{toks[j - 2].value}::{name}", j - 2
        out.append(Call(name, tok.line, _args(toks, i + 1), namespaced="::" in name))
    if any(t.kind == "op" and t.value == "::" for t in toks) and not any(c.namespaced for c in out):
        out.append(Call("::", toks[0].line, (), namespaced=True))


def _args(toks: tuple[Token, ...], open_at: int) -> tuple[tuple[Token, ...], ...]:
    args: list[tuple[Token, ...]] = []
    cur: list[Token] = []
    depth = 0
    for tok in toks[open_at + 1 :]:
        if tok.kind == "op" and tok.value in "([{":
            depth += 1
        elif tok.kind == "op" and tok.value in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and tok.kind == "op" and tok.value == ",":
            args.append(tuple(cur))
            cur = []
            continue
        cur.append(tok)
    if cur:
        args.append(tuple(cur))
    return tuple(args)
