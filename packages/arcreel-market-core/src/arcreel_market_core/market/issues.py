"""市场源诊断载体：稳定码 + 文件与 JSON 内定位 + locale-neutral 消息。

每个码都有 ``val_market_<code>`` 消息键，新增码必须同步各语言的消息。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from arcreel_market_core.validation_messages import Translator, ValidationMessage

MESSAGE_KEY_PREFIX = "val_market_"

ROOT_PATH = "$"

INDEX_FILENAME = "arcreel-market.json"


class MarketIssueCode(StrEnum):
    """市场源校验能产出的全部诊断码。"""

    SKILL_MANIFEST = "skill_manifest"
    SKILL_FRONTMATTER = "skill_frontmatter"
    SKILL_SIZE = "skill_size"
    SKILL_SECRET = "skill_secret"
    INDEX_TOO_LARGE = "index_too_large"
    INDEX_UNREADABLE = "index_unreadable"
    UNSUPPORTED_SCHEMA_VERSION = "unsupported_schema_version"
    MISSING_FIELD = "missing_field"
    INVALID_TYPE = "invalid_type"
    INVALID_VALUE = "invalid_value"

    SLUG_INVALID = "slug_invalid"
    SLUG_DUPLICATE = "slug_duplicate"
    SLUG_DIRECTORY_MISMATCH = "slug_directory_mismatch"

    PATH_NOT_RELATIVE = "path_not_relative"
    FILE_MISSING = "file_missing"
    SYMLINK_NOT_ALLOWED = "symlink_not_allowed"
    ICON_FORMAT_INVALID = "icon_format_invalid"
    ICON_TOO_LARGE = "icon_too_large"
    ICON_NOT_SQUARE = "icon_not_square"
    ICON_AMBIGUOUS = "icon_ambiguous"

    DEFINITION_UNREADABLE = "definition_unreadable"
    DEFINITION_INVALID = "definition_invalid"

    PROJECTION_MISMATCH = "projection_mismatch"

    MIN_APP_VERSION_INVALID = "min_app_version_invalid"


def message_key(code: MarketIssueCode) -> str:
    return f"{MESSAGE_KEY_PREFIX}{code.value}"


@dataclass(frozen=True)
class MarketIssue:
    """一条诊断。``file`` 是相对市场源根目录的文件，``path`` 是该 JSON 文件内的定位串。"""

    file: str
    path: str
    code: MarketIssueCode
    params: Mapping[str, Any] = field(default_factory=dict)

    @property
    def message(self) -> ValidationMessage:
        return ValidationMessage(message_key(self.code), self.params)

    def render(self, translate: Translator) -> str:
        """渲染成 ``file:path: [code] message`` 一行，供 CLI 与失败原因记录直接使用。"""
        return f"{self.file}:{self.path}: [{self.code.value}] {self.message.render(translate)}"


def index_issue(path: str, code: MarketIssueCode, **params: object) -> MarketIssue:
    return MarketIssue(INDEX_FILENAME, path, code, params)


def join_path(base: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{base}[{key}]"
    return key if base == ROOT_PATH else f"{base}.{key}"
