"""Strict parsing for the persisted project schema discriminator."""

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib.project.project_path_text import project_path_spellings, relativize_project_paths

logger = logging.getLogger(__name__)

CURRENT_PROJECT_SCHEMA_VERSION = 23
MIN_SUPPORTED_PROJECT_SCHEMA_VERSION = 22
MIN_SUPPORTED_APP_VERSION = "v0.40.0"
SQLITE_HISTORY_SCHEMA_VERSION = 21
STORYBOARD_BASIS_VERSION = 3


def needs_storyboard_upgrade(project: Mapping[str, object]) -> bool:
    """早期 v23 仍引用前镜，版本 2 已平移生成依据，但未规整正式文件和快照。"""
    return (
        project.get("schema_version") == 23
        and project.get("generation_mode") == "storyboard"
        and project.get("storyboard_basis_version") in (None, 2)
        and bool(project.get("episodes"))
    )


ProjectSchemaState = Literal["missing", "supported", "too_old", "too_new", "invalid"]


@dataclass(frozen=True, slots=True)
class ProjectSchemaStatus:
    """Classification of a project's persisted schema discriminator."""

    state: ProjectSchemaState
    version: int | None = None
    reason: str | None = None
    io_error: OSError | None = None
    legacy_storyboards: bool = False


def unsupported_project_schema_message(schema_version: int) -> str:
    """Actionable guidance when a project directory or archive predates the v0.40.0 (v22) baseline."""
    return (
        f"project schema v{schema_version} is older than the minimum supported "
        f"v{MIN_SUPPORTED_PROJECT_SCHEMA_VERSION} ({MIN_SUPPORTED_APP_VERSION}); "
        f"open or import and upgrade this project in ArcReel {MIN_SUPPORTED_APP_VERSION} first "
        "before migrating to 1.0.0"
    )


def future_project_schema_message(
    schema_version: int,
    *,
    max_supported: int = CURRENT_PROJECT_SCHEMA_VERSION,
) -> str:
    """Actionable guidance when a project was written by a newer ArcReel release."""
    return (
        f"project schema v{schema_version} is newer than the supported "
        f"v{max_supported}; upgrade ArcReel before opening or modifying this project"
    )


def invalid_project_schema_message(detail: str) -> str:
    """Actionable guidance when project.json or its schema_version cannot be parsed."""
    return f"project.json has an invalid schema_version ({detail}); repair project.json before continuing"


def parse_project_schema_version(project: Mapping[str, object]) -> int:
    """Return a canonical non-negative version without coercing corrupt data."""

    raw_version = project.get("schema_version")
    if raw_version is None:
        return 0
    if type(raw_version) is not int or raw_version < 0:
        raise ValueError(f"schema_version must be an integer, got {raw_version!r}")
    return raw_version


def parse_supported_project_schema_version(project: Mapping[str, object]) -> int:
    """Return a strictly parsed schema version not newer than the supported version."""

    version = parse_project_schema_version(project)
    if version > CURRENT_PROJECT_SCHEMA_VERSION:
        raise ValueError(f"schema_version {version} is newer than supported version {CURRENT_PROJECT_SCHEMA_VERSION}")
    return version


def inspect_project_schema(
    project_dir: Path,
    *,
    project: object = None,
    current_version: int | None = None,
) -> ProjectSchemaStatus:
    """Classify a project's schema compatibility without mutating disk."""

    max_supported = CURRENT_PROJECT_SCHEMA_VERSION if current_version is None else current_version
    data: object = project
    if data is None:
        project_file = project_dir / "project.json"
        try:
            raw = project_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ProjectSchemaStatus("missing")
        except OSError as exc:
            logger.warning("无法读取项目元数据 %s: %s", project_file, exc)
            sanitized = relativize_project_paths(str(exc), project_path_spellings(project_dir))
            return ProjectSchemaStatus("invalid", reason=invalid_project_schema_message(sanitized), io_error=exc)
        except UnicodeDecodeError as exc:
            logger.warning("无法读取项目元数据 %s: %s", project_file, exc)
            sanitized = relativize_project_paths(str(exc), project_path_spellings(project_dir))
            return ProjectSchemaStatus("invalid", reason=invalid_project_schema_message(sanitized))
        try:
            data = json.loads(raw)
        except ValueError as exc:
            return ProjectSchemaStatus("invalid", reason=invalid_project_schema_message(str(exc)))

    if not isinstance(data, Mapping):
        return ProjectSchemaStatus(
            "invalid",
            reason=invalid_project_schema_message("project.json must be a JSON object"),
        )
    try:
        version = parse_project_schema_version(data)
    except ValueError as exc:
        return ProjectSchemaStatus("invalid", reason=invalid_project_schema_message(str(exc)))

    if version < MIN_SUPPORTED_PROJECT_SCHEMA_VERSION:
        return ProjectSchemaStatus(
            "too_old",
            version=version,
            reason=unsupported_project_schema_message(version),
        )
    if version > max_supported:
        return ProjectSchemaStatus(
            "too_new",
            version=version,
            reason=future_project_schema_message(version, max_supported=max_supported),
        )
    return ProjectSchemaStatus(
        "supported",
        version=version,
        legacy_storyboards=needs_storyboard_upgrade(data),
    )


def project_dir_has_supported_schema(
    project_dir: Path,
    *,
    current_version: int | None = None,
) -> bool:
    """Return whether ``project_dir`` has a readable, supported ``schema_version``."""

    return inspect_project_schema(project_dir, current_version=current_version).state == "supported"


def project_schema_uses_sqlite_history(version: int) -> bool:
    """Return whether a supported project schema version stores version history in SQLite."""

    return SQLITE_HISTORY_SCHEMA_VERSION <= version <= CURRENT_PROJECT_SCHEMA_VERSION


def project_schema_is_current(project: Mapping[str, object]) -> bool:
    """Return whether a strictly parsed project uses the current schema."""

    return parse_supported_project_schema_version(project) == CURRENT_PROJECT_SCHEMA_VERSION


__all__ = [
    "CURRENT_PROJECT_SCHEMA_VERSION",
    "MIN_SUPPORTED_APP_VERSION",
    "MIN_SUPPORTED_PROJECT_SCHEMA_VERSION",
    "SQLITE_HISTORY_SCHEMA_VERSION",
    "STORYBOARD_BASIS_VERSION",
    "ProjectSchemaState",
    "ProjectSchemaStatus",
    "future_project_schema_message",
    "inspect_project_schema",
    "invalid_project_schema_message",
    "needs_storyboard_upgrade",
    "parse_project_schema_version",
    "parse_supported_project_schema_version",
    "project_dir_has_supported_schema",
    "project_schema_is_current",
    "project_schema_uses_sqlite_history",
    "unsupported_project_schema_message",
]
