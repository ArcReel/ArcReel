"""校验索引、端点定义、技能清单及其引用的文件。"""

from pathlib import Path, PurePosixPath
from typing import Any, cast

from arcreel_market_core import MAX_INDEX_BYTES

from .entry import check_entry_definition
from .fetch import MarketPayloadNotJsonError, decode_json_payload
from .icon import inspect_icon
from .index import ENTRY_TYPES, InvalidIndexError, SkillIndexEntry, UnsupportedIndexSchemaError, parse_index
from .issues import INDEX_FILENAME, ROOT_PATH, MarketIssue, MarketIssueCode, join_path
from .skill import SKILLS_DIR, read_skill_directory, verify_skill_entry


def read_json_file(path: Path) -> Any:
    """读一份 UTF-8 JSON 文件；读不到或解析不了（含嵌套过深）时抛 ``ValueError``，消息即原因。"""
    try:
        return decode_json_payload(path.read_bytes())
    except (OSError, MarketPayloadNotJsonError) as exc:
        raise ValueError(str(exc)) from exc


def read_index_document(root: Path) -> Any:
    """读 ``root`` 下的索引。索引是生成物、应为普通文件：符号链接不跟随，否则会读入链接指向的任意文件。"""
    path = root / INDEX_FILENAME
    if path.is_symlink():
        raise ValueError(f"{INDEX_FILENAME} is a symbolic link")
    return read_json_file(path)


def index_size_issue(size: int) -> MarketIssue | None:
    if size <= MAX_INDEX_BYTES:
        return None
    return MarketIssue(
        INDEX_FILENAME, ROOT_PATH, MarketIssueCode.INDEX_TOO_LARGE, {"size": size, "limit": MAX_INDEX_BYTES}
    )


def check_source(root: Path) -> list[MarketIssue]:
    """校验 ``root`` 下的市场源，返回全部诊断；空列表即合规。"""
    try:
        if issue := index_size_issue((root / INDEX_FILENAME).lstat().st_size):
            return [issue]
        document = read_index_document(root)
    except (OSError, ValueError) as exc:
        return [MarketIssue(INDEX_FILENAME, ROOT_PATH, MarketIssueCode.INDEX_UNREADABLE, {"detail": str(exc)})]
    return check_source_document(root, document)


def check_source_document(root: Path, document: object) -> list[MarketIssue]:
    """校验已读取的索引及其引用文件，供 ``check`` 与生成器共用往返闸门。"""
    try:
        index = parse_index(document)
    except UnsupportedIndexSchemaError as exc:
        return [
            MarketIssue(
                INDEX_FILENAME,
                "schema_version",
                MarketIssueCode.UNSUPPORTED_SCHEMA_VERSION,
                {"version": exc.version, "supported": exc.supported},
            )
        ]
    except InvalidIndexError as exc:
        return list(exc.issues)

    document = cast(dict[str, Any], document)
    root_resolved = root.resolve()
    positions = [i for i, raw in enumerate(document["entries"]) if raw["type"] in ENTRY_TYPES]
    issues: list[MarketIssue] = []
    seen_slugs: set[str] = set()
    for position, entry in zip(positions, index.entries, strict=True):
        entry_path = f"entries[{position}]"
        slug_path = join_path(entry_path, "slug")
        if entry.slug in seen_slugs:
            issues.append(_index_issue(slug_path, MarketIssueCode.SLUG_DUPLICATE, slug=entry.slug))
        seen_slugs.add(entry.slug)
        if isinstance(entry, SkillIndexEntry):
            if link := _find_symlink(root, entry.path):
                issues.append(_index_issue(entry_path, MarketIssueCode.SYMLINK_NOT_ALLOWED, value=link))
                continue
            try:
                verify_skill_entry(entry, read_skill_directory(root / entry.path))
            except InvalidIndexError as exc:
                issues.extend(exc.issues)
            continue
        directory = PurePosixPath(entry.path).parent.name
        if directory != entry.slug:
            issues.append(
                _index_issue(slug_path, MarketIssueCode.SLUG_DIRECTORY_MISMATCH, slug=entry.slug, directory=directory)
            )

        if entry.icon is not None:
            icon_file = _referenced_file(root, root_resolved, entry.icon, join_path(entry_path, "icon"), issues)
            if icon_file is not None:
                issues.extend(inspect_icon(entry.icon, icon_file.read_bytes()))

        definition_file = _referenced_file(root, root_resolved, entry.path, join_path(entry_path, "path"), issues)
        if definition_file is None:
            continue
        try:
            definition = read_json_file(definition_file)
        except ValueError as exc:
            issues.append(
                MarketIssue(entry.path, ROOT_PATH, MarketIssueCode.DEFINITION_UNREADABLE, {"detail": str(exc)})
            )
            continue
        issues.extend(check_entry_definition(entry, definition, definition_file=entry.path, entry_path=entry_path))
    skills = root / SKILLS_DIR
    if skills.is_symlink() or skills.is_junction():
        issues.append(_index_issue(SKILLS_DIR, MarketIssueCode.SYMLINK_NOT_ALLOWED, value=SKILLS_DIR))
    elif skills.is_dir():
        listed = {entry.slug for entry in index.entries if isinstance(entry, SkillIndexEntry)}
        issues.extend(
            _index_issue(f"skills/{folder.name}", MarketIssueCode.SKILL_MANIFEST)
            for folder in skills.iterdir()
            if (folder.is_symlink() or folder.is_dir()) and folder.name not in listed
        )
    return issues


def _find_symlink(root: Path, relative: str) -> str | None:
    """``relative`` 沿途（含自身）第一个是符号链接的路径段，以相对 ``root`` 的 POSIX 路径返回；没有则 None。

    客户端经 GitHub raw 抓取文件，raw 对符号链接返回链接目标路径文本而非目标内容，所以市场源里被引用的
    文件及其所在目录都必须是实体。
    """
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink() or current.is_junction():
            return current.relative_to(root).as_posix()
    return None


def _referenced_file(
    root: Path, root_resolved: Path, relative: str, location: str, issues: list[MarketIssue]
) -> Path | None:
    """解析索引引用的仓内文件；沿途有符号链接、越出市场源、不存在或解析不了时记诊断并返回 None。"""
    if (link := _find_symlink(root, relative)) is not None:
        issues.append(_index_issue(location, MarketIssueCode.SYMLINK_NOT_ALLOWED, value=link))
        return None
    try:
        resolved = (root / relative).resolve()
    except OSError, RuntimeError:
        issues.append(_index_issue(location, MarketIssueCode.FILE_MISSING, value=relative))
        return None
    if not resolved.is_relative_to(root_resolved):
        issues.append(_index_issue(location, MarketIssueCode.PATH_NOT_RELATIVE, value=relative))
        return None
    if not resolved.is_file():
        issues.append(_index_issue(location, MarketIssueCode.FILE_MISSING, value=relative))
        return None
    return resolved


def _index_issue(path: str, code: MarketIssueCode, **params: str) -> MarketIssue:
    return MarketIssue(INDEX_FILENAME, path, code, params)
