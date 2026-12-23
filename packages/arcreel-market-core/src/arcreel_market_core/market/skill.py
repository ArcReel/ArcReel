"""Project a skill folder into the same entry for source CI, submissions and downloads."""

import base64
import binascii
import hashlib
import ntpath
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from arcreel_market_core.endpoint_definition import parse_semver

from .icon import inspect_icon
from .index import INDEX_SCHEMA_VERSION, SKILL_ENTRY_TYPE, InvalidIndexError, SkillIndexEntry, parse_index
from .issues import ROOT_PATH, MarketIssue, MarketIssueCode
from .skill_paths import has_scripts

SKILLS_DIR = "skills"
MAX_SKILL_BYTES = 32 * 1024 * 1024
MAX_MARKDOWN_BYTES = 512 * 1024
MAX_SKILL_FILES = 256

_SECRET = re.compile(
    rb"\b(?:sk-(?:proj-)?[\w-]{12,}|gh[pousr]_[\w-]{16,}|github_pat_[\w-]{16,}|AKIA[A-Z0-9]{16}|AIza[\w-]{30,})"
    rb"|https?://[^/\s:@]+:[^/\s@$<>{}]+@"
    rb"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)

# Keep spaces inside quoted values. For bare Authorization values include the scheme
# so a reference such as Bearer $TOKEN is inspected as a whole.
_KEY_ASSIGN = re.compile(
    rb"(?:api[_-]?key|access[_-]?key|private[_-]?key|token|secret|password|passwd|authorization|credential|cookie)"
    rb"""["']?[ \t]*+[:=][ \t]*+""",
    re.IGNORECASE,
)
_VALUE = re.compile(
    rb"""([fbur]{1,2})?"([^"\\\r\n]*+(?:\\.[^"\\\r\n]*+)*+)"|([fbur]{1,2})?'([^'\\\r\n]*+(?:\\.[^'\\\r\n]*+)*+)'"""
    rb"""|((?:(?:basic|bearer)[ \t]+)?(?:\$\{\w+(?::?-)?\}|[^\s"',;)}\]]+))""",
    re.IGNORECASE,
)
_SCHEME_PREFIX = re.compile(rb"(?:basic|bearer)[ \t]+", re.IGNORECASE)
_PLACEHOLDER = re.compile(
    rb"(?:(?:basic|bearer)[ \t]+)?"
    rb"""(?:\$\w+|\$\{\w+(?::?-)?\}|\{\{[^"'\r\n}]*\}\}|\{[a-z_]\w*(?:\.[a-z_]\w*)*\}|<[^"'\r\n>]*>|YOUR_\w+|REPLACE_ME|example|true|false|null|none)""",
    re.IGNORECASE,
)
# Outside assignments only recognize complete header values, never a phrase in prose.
_AUTH_VALUE = re.compile(
    rb"""(?:^|(?:[fbur]{1,2})?(['"]))(basic|bearer)[ \t]+([a-z0-9_~+./-]+={0,2})(?(1)\1|[ \t]*\r?$)""",
    re.IGNORECASE | re.MULTILINE,
)

_SCRIPT_SUFFIXES = (".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rb", ".php", ".go", ".rs")
_IDENTIFIER = r"[a-zA-Z_]\w*+"
_CHAIN = rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})*"
_EMPTY_LITERAL = r"""(?:""|''|None|null|undefined)"""
_KEY = rf"""[ \t]*+(?:"[^"\\\r\n]++"|'[^'\\\r\n]++'|{_IDENTIFIER})[ \t]*+"""
_EMPTY = rf"(?:,[ \t]*+{_EMPTY_LITERAL}[ \t]*+)?+"
_SAFE_ARG = rf"""(?:(?>{_CHAIN})|""|'')"""
_SAFE_ARGS = rf"\([ \t]*+(?:{_SAFE_ARG}[ \t]*+(?:,[ \t]*+{_SAFE_ARG}[ \t]*+)*+)?+\)"
_SAFE_CALL = rf"(?>{_CHAIN}{_SAFE_ARGS})"
_FALLBACK = rf"(?:[ \t]++(?:or|\|\||\?\?)[ \t]++{_EMPTY_LITERAL})?+"
_LINE_END = rf"{_FALLBACK}[ \t]*+(?:[}}\])]++[ \t]*+)?+(?:,[ \t]*+|;[ \t]*+)?+(?:(?:\#|//)|\r?$)"
_ENV_REFERENCE = re.compile(
    rf"""(?:
        (?:os\.|process\.)?env(?:iron)?(?:\.{_IDENTIFIER}|\[{_KEY}\]|\.get\({_KEY}{_EMPTY}\))
        |os\.getenv\({_KEY}{_EMPTY}\)
    ){_LINE_END}""".encode(),
    re.IGNORECASE | re.MULTILINE | re.VERBOSE,
)
_RUNTIME_REFERENCE = re.compile(
    rf"""(?:
        {_CHAIN}(?:\.{_IDENTIFIER}|\[{_KEY}\])
        |{_CHAIN}\.get\({_KEY}{_EMPTY}\)
        |{_SAFE_CALL}
    ){_LINE_END}""".encode(),
    re.MULTILINE | re.VERBOSE,
)
_FSTRING_SCHEME = re.compile(rb"(?:basic|bearer|key|token|api[_-]?key)[ \t]++(?=\{(?!\{))", re.IGNORECASE)
# Match one complete field at the cursor. A quoted lookup key can itself contain ':' or '}'.
_FSTRING_FIELD = re.compile(
    rf"""
    \{{[ \t]*+
    (?>
        os\.getenv\({_KEY}{_EMPTY}\)
        |(?>{_CHAIN})(?:\[{_KEY}\]|(?<=\.get)\({_KEY}{_EMPTY}\)|{_SAFE_ARGS})?+
    )
    [ \t]*+(?:![rsa])?+(?::[<>=^]?+\d*+(?:\.\d++)?+[a-zA-Z%]?+)?+\}}
    """.encode(),
    re.VERBOSE,
)
_FSTRING_TERNARY = rf"""(?:[ \t]++if\b[^\r\n#`'"\\]*?\belse[ \t]++(?:{_EMPTY_LITERAL}|\{{[ \t]*+\}}|(?>{_CHAIN})))"""
_FSTRING_NEXT_ENTRY = (
    rf""",[ \t]*+(?:(?:"[^"\\\r\n]*+"|'[^'\\\r\n]*+')[ \t]*+:|{_IDENTIFIER}[ \t]*+(?:=(?!=)|:)|\*\*{_IDENTIFIER})"""
)
_FSTRING_END = re.compile(
    rf"(?:`|(?:{_FSTRING_TERNARY})?+(?>(?:[ \t]*+[}}\])])++)?+(?:{_FSTRING_TERNARY})?+[ \t]*+(?:{_FSTRING_NEXT_ENTRY}|;|(?:,[ \t]*+)?+(?:(?:\#|//)|\r?$)))".encode(),
    re.MULTILINE,
)


def _is_safe_fstring(value: bytes) -> bool:
    scheme = _FSTRING_SCHEME.match(value)
    pos = literal_start = scheme.end() if scheme else 0
    has_field = False
    while pos < len(value):
        if value.startswith((b"{{", b"}}"), pos):
            pos += 2
        elif value[pos] in b" \t:/-_.,;@$":
            pos += 1
        else:
            if len(value[literal_start:pos].strip()) >= 4:
                return False
            field = _FSTRING_FIELD.match(value, pos)
            if field is None:
                return False
            has_field = True
            pos = literal_start = field.end()
    return has_field and len(value[literal_start:].strip()) < 4


def _line_limit(content: bytes, pos: int) -> int:
    nl = content.find(b"\n", pos)
    cr = content.find(b"\r", pos)
    if nl == -1:
        return len(content) if cr == -1 else cr
    return nl if cr == -1 or nl < cr else cr


def contains_secret(content: bytes, *, path: str = "") -> bool:
    if _SECRET.search(content):
        return True
    script = path.lower().endswith(_SCRIPT_SUFFIXES)
    skip_until = no_angle_until = no_mustache_until = line_end = 0
    for key_match in _KEY_ASSIGN.finditer(content):
        if key_match.start() < skip_until:
            continue
        start = key_match.end()
        if (ref := _ENV_REFERENCE.match(content, start)) or (
            script and (ref := _RUNTIME_REFERENCE.match(content, start))
        ):
            skip_until = ref.end()
            continue
        scheme = _SCHEME_PREFIX.match(content, start)
        probe = scheme.end() if scheme else start
        bracket_end = -1
        if probe < len(content) and content[probe] == 60 and probe >= no_angle_until:
            if probe >= line_end:
                line_end = _line_limit(content, probe)
            gt = content.find(b">", probe + 1, line_end)
            if gt == -1:
                no_angle_until = line_end
            else:
                bracket_end = gt + 1
        elif content.startswith(b"{{", probe) and probe >= no_mustache_until:
            if probe == start:
                inner = _KEY_ASSIGN.match(content, probe + 2)
                if inner and content.startswith(b"{{", inner.end()):
                    continue
            if probe >= line_end:
                line_end = _line_limit(content, probe)
            rb = content.find(b"}", probe + 2, line_end)
            if rb == -1:
                no_mustache_until = line_end
            elif not content.startswith(b"}}", rb):
                no_mustache_until = rb
            else:
                bracket_end = rb + 2
        if bracket_end != -1:
            value = content[start:bracket_end].strip()
            skip_until = bracket_end
            if len(value) >= 4 and not _PLACEHOLDER.fullmatch(value):
                return True
            continue
        val_match = _VALUE.match(content, start)
        if val_match is None:
            continue
        double_prefix, double, single_prefix, single, bare = val_match.groups(b"")
        value = double or single or bare
        skip_until = val_match.end()
        if b"f" in (double_prefix or single_prefix).lower() and (b"{" in value or b"}" in value):
            if not _is_safe_fstring(value) or not _FSTRING_END.match(content, skip_until):
                return True
            continue
        value = value.strip()
        if (len(value) >= 4 or (len(value) >= 2 and (b"(" in value or b"[" in value))) and not _PLACEHOLDER.fullmatch(
            value
        ):
            return True
    for match in _AUTH_VALUE.finditer(content):
        scheme, token = match.group(2, 3)
        if _PLACEHOLDER.fullmatch(token):
            continue
        if scheme.lower() == b"bearer":
            if len(token) >= 8:
                return True
        else:
            try:
                if b":" in base64.b64decode(token, validate=True):
                    return True
            except binascii.Error:
                continue
    return False


def _error(file: str, code: MarketIssueCode, **params: str) -> InvalidIndexError:
    return InvalidIndexError([MarketIssue(file, ROOT_PATH, code, params)])


def read_skill_directory(directory: Path) -> dict[str, bytes]:
    files = {}
    remaining = MAX_SKILL_BYTES
    if directory.is_symlink() or directory.is_junction():
        raise _error(directory.name, MarketIssueCode.SYMLINK_NOT_ALLOWED, value=directory.name)
    if not directory.is_dir():
        raise _error(directory.name, MarketIssueCode.FILE_MISSING, value=directory.name)
    pending = [directory]
    while pending:
        for path in pending.pop().iterdir():
            rel = path.relative_to(directory)
            if path.is_symlink() or path.is_junction():
                raise _error(rel.as_posix(), MarketIssueCode.SYMLINK_NOT_ALLOWED, value=rel.as_posix())
            if len(rel.parts) > 32 or ntpath.isreserved(path.name) or "\\" in path.name:
                raise _error(rel.as_posix(), MarketIssueCode.PATH_NOT_RELATIVE, value=rel.as_posix())
            if path.is_dir():
                pending.append(path)
                continue
            if not path.is_file() or len(files) >= MAX_SKILL_FILES or path.stat().st_size > remaining:
                raise _error(rel.as_posix(), MarketIssueCode.SKILL_SIZE)
            content = path.read_bytes()
            remaining -= len(content)
            files[rel.as_posix()] = content
    return files


def _frontmatter(slug: str, content: bytes) -> dict[str, Any]:
    invalid = _error(f"skills/{slug}/SKILL.md", MarketIssueCode.SKILL_FRONTMATTER, slug=slug)
    try:
        lines = content.decode("utf-8-sig").splitlines()
        if not lines or lines[0] != "---":
            raise invalid
        header = yaml.safe_load("\n".join(lines[1 : lines.index("---", 1)]))
    except yaml.YAMLError, ValueError, RecursionError, OverflowError:
        raise invalid from None
    if (
        not isinstance(header, dict)
        or header.get("name") != slug
        or not isinstance(header.get("description"), str)
        or not header["description"].strip()
        or not isinstance(header.get("user-invocable", True), bool)
    ):
        raise invalid
    meta = header.get("metadata")
    if not isinstance(meta, dict):
        meta = {}
    metadata = {**meta, **header}
    projection = {
        "name": slug,
        "description": header["description"].strip(),
        "author": metadata.get("author", "Anonymous"),
        "version": metadata.get("version", "1.0.0"),
    }
    for key in ("homepage", "min_app_version"):
        if key in metadata:
            projection[key] = metadata[key]
    if any(not isinstance(value, str) or not value.strip() for value in projection.values()):
        raise invalid
    if parse_semver(projection["version"]) is None:
        raise invalid
    projection["user_invocable"] = header.get("user-invocable", True)
    raw_icon = meta["icon"] if "icon" in meta else header.get("icon")
    if isinstance(raw_icon, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", raw_icon.strip().lower()):
        projection["icon_name"] = raw_icon.strip().lower()
    title = meta.get("title") or header.get("title")
    if isinstance(title, str) and title.strip():
        projection["title"] = title.strip()
    return projection


def _skill_document(slug: str, files: Mapping[str, bytes]) -> dict[str, Any]:
    path = f"{SKILLS_DIR}/{slug}"
    markdown = files.get("SKILL.md")
    if markdown is None:
        raise _error(path, MarketIssueCode.FILE_MISSING, value="SKILL.md")
    if (
        len(markdown) > MAX_MARKDOWN_BYTES
        or len(files) > MAX_SKILL_FILES
        or sum(map(len, files.values())) > MAX_SKILL_BYTES
    ):
        raise _error(path, MarketIssueCode.SKILL_SIZE)
    manifest = []
    for name, content in sorted(files.items()):
        if contains_secret(content, path=name):
            raise _error(f"{path}/{name}", MarketIssueCode.SKILL_SECRET)
        manifest.append({"path": name, "sha256": hashlib.sha256(content).hexdigest()})
    entry = {
        "type": SKILL_ENTRY_TYPE,
        "slug": slug,
        "path": path,
        **_frontmatter(slug, markdown),
        "files": manifest,
        "has_scripts": has_scripts(list(files)),
    }
    for name, content in files.items():
        if "/" not in name and name.startswith("icon."):
            entry["icon"] = f"{path}/{name}"
            if issues := inspect_icon(entry["icon"], content):
                raise InvalidIndexError(issues)
    return entry


def build_skill_entry(slug: str, files: Mapping[str, bytes]) -> dict[str, Any]:
    entry = _skill_document(slug, files)
    parse_index({"schema_version": INDEX_SCHEMA_VERSION, "name": "market", "entries": [entry]})
    return entry


def verify_skill_entry(entry: SkillIndexEntry, files: Mapping[str, bytes]) -> None:
    expected = _skill_document(entry.slug, files)
    # Older indexes only contain the slug and manifest.
    if entry.user_invocable is None:
        expected.pop("user_invocable")
    if entry.icon_name is None:
        expected.pop("icon_name", None)
    if entry.title is None:
        expected.pop("title", None)
    parsed = parse_index({"schema_version": INDEX_SCHEMA_VERSION, "name": "market", "entries": [expected]})
    if parsed.entries[0] != entry:
        raise _error(entry.path, MarketIssueCode.SKILL_MANIFEST)
