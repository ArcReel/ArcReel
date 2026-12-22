"""市场源索引的 schema 与读取口径（校验规则 ①）。

:func:`parse_index` 先按主版本判定能否读，再过 ``index_schema.json`` 整份判定，最后投影出当前
版本认识的条目。纯逻辑：输入是已解析的 JSON 值。
"""

import json
import ntpath
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from arcreel_market_core.endpoint_definition import parse_semver

from .issues import INDEX_FILENAME, ROOT_PATH, MarketIssue, MarketIssueCode, join_path
from .skill_paths import has_scripts, valid_skill_paths

INDEX_SCHEMA_PATH = Path(__file__).parent / "index_schema.json"

INDEX_SCHEMA_VERSION = "1.1.0"

ENDPOINT_ENTRY_TYPE = "endpoint"
SKILL_ENTRY_TYPE = "skill"
ENTRY_TYPES = (ENDPOINT_ENTRY_TYPE, SKILL_ENTRY_TYPE)

_FORMAT_CODES = {
    "slug": MarketIssueCode.SLUG_INVALID,
    "path": MarketIssueCode.PATH_NOT_RELATIVE,
    "icon": MarketIssueCode.PATH_NOT_RELATIVE,
    "min_app_version": MarketIssueCode.MIN_APP_VERSION_INVALID,
}

_FORMAT_KEYWORDS = frozenset({"pattern", "not"})


@dataclass(frozen=True)
class MarketIndexEntry:
    """``path`` / ``icon`` 是相对索引所在目录的路径。"""

    type: str
    slug: str
    path: str
    name: str
    author: str
    version: str
    media_type: str
    description: str | None = None
    homepage: str | None = None
    icon: str | None = None
    min_app_version: str | None = None


@dataclass(frozen=True)
class SkillFile:
    path: str
    sha256: str


@dataclass(frozen=True, kw_only=True)
class SkillIndexEntry(MarketIndexEntry):
    files: tuple[SkillFile, ...]
    has_scripts: bool
    user_invocable: bool | None = None
    title: str | None = None
    icon_name: str | None = None


@dataclass(frozen=True)
class MarketIndex:
    schema_version: str
    name: str
    entries: tuple[MarketIndexEntry, ...]
    description: str | None = None
    homepage: str | None = None


class MarketIndexError(Exception):
    """索引不可用。"""


class UnsupportedIndexSchemaError(MarketIndexError):
    """索引主版本高于本客户端，整份拒读。"""

    def __init__(self, version: str) -> None:
        super().__init__(f"unsupported market index schema_version {version}")
        self.version = version
        self.supported = INDEX_SCHEMA_VERSION


class InvalidIndexError(MarketIndexError):
    """索引未过 schema；任一条目不合规即整份无效。"""

    def __init__(self, issues: Sequence[MarketIssue]) -> None:
        super().__init__(f"invalid market index ({len(issues)} issues)")
        self.issues = tuple(issues)


@cache
def load_index_schema() -> dict[str, Any]:
    return json.loads(INDEX_SCHEMA_PATH.read_text(encoding="utf-8"))


@cache
def _index_validator() -> Draft202012Validator:
    schema = load_index_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def parse_index(document: object) -> MarketIndex:
    """按客户端兼容口径读一份索引。

    Raises:
        UnsupportedIndexSchemaError: 主版本高于本客户端（先于 schema 判定：新主版本的形状本就判不了）。
        InvalidIndexError: 未过索引 schema。
    """
    if isinstance(document, dict):
        declared = parse_semver(document.get("schema_version"))
        supported = parse_semver(INDEX_SCHEMA_VERSION)
        if declared is not None and supported is not None and declared[0] > supported[0]:
            raise UnsupportedIndexSchemaError(str(document["schema_version"]))
    issues = index_schema_issues(document)
    if issues or not isinstance(document, dict):
        raise InvalidIndexError(issues)
    return MarketIndex(
        schema_version=document["schema_version"],
        name=document["name"],
        description=document.get("description"),
        homepage=document.get("homepage"),
        entries=tuple(_project_entry(entry) for entry in document["entries"] if entry["type"] in ENTRY_TYPES),
    )


def index_schema_issues(document: object) -> list[MarketIssue]:
    """索引过 schema 的全部诊断，按出现位置排序、去重。"""
    issues: list[MarketIssue] = []
    seen: set[tuple[str, str, str]] = set()
    errors = sorted(
        _index_validator().iter_errors(cast(Any, document)), key=lambda error: _sort_key(error.absolute_path)
    )
    for error in errors:
        for issue in _translate(error):
            identity = (issue.path, issue.code.value, repr(sorted(issue.params.items())))
            if identity not in seen:
                seen.add(identity)
                issues.append(issue)
    return issues


def _project_entry(entry: dict[str, Any]) -> MarketIndexEntry:
    if entry["type"] == SKILL_ENTRY_TYPE:
        files = tuple(SkillFile(file["path"], file["sha256"]) for file in entry["files"])
        slug = entry["slug"]
        paths = [file.path for file in files]
        icons = [path for path in paths if "/" not in path and path.startswith("icon.")]
        if (
            entry["name"] != slug
            or ntpath.isreserved(slug)
            or entry["path"] != f"skills/{slug}"
            or not valid_skill_paths(paths)
            or entry["has_scripts"] != has_scripts(paths)
            or len(icons) > 1
            or entry.get("icon") != (f"skills/{slug}/{icons[0]}" if icons else None)
        ):
            raise InvalidIndexError([_issue(f"skills/{slug}", MarketIssueCode.SKILL_MANIFEST)])
        return SkillIndexEntry(
            type=SKILL_ENTRY_TYPE,
            slug=slug,
            path=entry["path"],
            name=entry["name"],
            author=entry["author"],
            version=entry["version"],
            media_type="",
            description=entry["description"],
            homepage=entry.get("homepage"),
            icon=entry.get("icon"),
            min_app_version=entry.get("min_app_version"),
            files=files,
            has_scripts=entry["has_scripts"],
            user_invocable=entry.get("user_invocable"),
            title=entry.get("title"),
            icon_name=entry.get("icon_name"),
        )
    return MarketIndexEntry(
        type=entry["type"],
        slug=entry["slug"],
        path=entry["path"],
        name=entry["name"],
        author=entry["author"],
        version=entry["version"],
        media_type=entry["media_type"],
        description=entry.get("description"),
        homepage=entry.get("homepage"),
        icon=entry.get("icon"),
        min_app_version=entry.get("min_app_version"),
    )


def _sort_key(parts: Sequence[str | int]) -> tuple[tuple[int, str | int], ...]:
    return tuple((0, part) if isinstance(part, int) else (1, part) for part in parts)


def _translate(error: ValidationError) -> Iterator[MarketIssue]:
    path = _format_path(error.absolute_path)
    keyword = str(error.validator)
    if keyword == "required":
        instance = error.instance if isinstance(error.instance, dict) else {}
        required = error.validator_value if isinstance(error.validator_value, list) else []
        for name in required:
            if name not in instance:
                yield _issue(path, MarketIssueCode.MISSING_FIELD, field=str(name))
        return
    if keyword == "type":
        yield _issue(path, MarketIssueCode.INVALID_TYPE, expected=str(error.validator_value))
        return
    field_name = error.absolute_path[-1] if error.absolute_path else None
    format_code = _FORMAT_CODES.get(field_name) if isinstance(field_name, str) else None
    if format_code is not None and keyword in _FORMAT_KEYWORDS:
        yield _issue(path, format_code, value=str(error.instance))
        return
    yield _issue(path, MarketIssueCode.INVALID_VALUE, keyword=keyword, constraint=str(error.validator_value))


def _issue(path: str, code: MarketIssueCode, **params: str) -> MarketIssue:
    return MarketIssue(INDEX_FILENAME, path, code, params)


def _format_path(parts: Sequence[str | int]) -> str:
    path = ROOT_PATH
    for part in parts:
        path = join_path(path, part)
    return path
