"""Cross-engine Agent profile projection and minimal managed baseline manifest.

The project runtime reads ``AGENTS.md`` and merged ``.agents/skills/<skill-name>/``
(natively read by Codex, Antigravity, and Pi). For Claude Code compatibility, each canonical
skill directory is projected to ``.claude/skills/<skill-name>`` via relative symlink (POSIX) or
NTFS directory junction (Windows, with automatic copy fallback), paired with a thin ``CLAUDE.md``
bridge containing ``@AGENTS.md``.

The manifest at ``{project_dir}/.arcreel_profile_manifest.json`` tracks skill ownership, folder hashes and
user deletions (tombstones) so upgrades update unmodified built-in files while preserving user
customizations and deletions. Legacy ``schema_version == 1`` projects undergo a one-time cleanup
of unmodified ``.claude/`` built-in files while retaining user-modified and user-only files.
"""

import contextlib
import dataclasses
import errno
import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Iterable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, cast

import portalocker

from lib.agent.skill_files import (
    LOCK,
    SKILL_PREFIX,
    Catalog,
    Files,
    SharedSkillSources,
    Skill,
    catalog,
    checked_path,
    load_shared_skill_sources,
    own_hash,
    project_skills_dir,
    read_folder,
    read_folder_with_hash,
    read_lock,
    replace_folder,
    save_lock,
    skill_with_digest,
    valid_name,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.infra.api_errors import ConflictError
from lib.infra.content_digest import sha256_file
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.project import project_trash

logger = logging.getLogger(__name__)

MANIFEST_FILENAME = ".arcreel_profile_manifest.json"
LOCK_FILENAME = ".profile_sync.lock"
MANIFEST_SCHEMA_VERSION = 2
_LEGACY_MANIFEST_SCHEMA_VERSION = 1
EXPECTED_PROFILE_ID = "arcreel/builtin"
LOCK_TIMEOUT_SECONDS = 10

_PROFILE_TREE_ROOT = ".agents"
_PROFILE_TOP_FILE = "AGENTS.md"
_LEGACY_TREE_ROOT = ".claude"
_LEGACY_TOP_FILE = "CLAUDE.md"
_SKILLS_SUBDIR = "skills"
CLAUDE_BRIDGE_CONTENT = "@AGENTS.md\n"


class ProfileMissingError(RuntimeError):
    """profile 目录不存在 → 部署错误。物化流程拒绝运行以防 mass prune 所有项目。"""


class ProfileEmptyError(RuntimeError):
    """profile 目录无可物化文件 → 部署错误。同上拒绝运行。"""


class ProfileMisconfiguredError(RuntimeError):
    """profile 端变体文件不合法（成对缺失或与通用文件并存）→ 部署错误。物化流程拒绝运行。"""


ContentMode = Literal["narration", "drama", "ad"]
VALID_CONTENT_MODES: frozenset[str] = frozenset({"narration", "drama", "ad"})
ProjectionMode = Literal["symlink", "junction", "copy"]


def _is_windows() -> bool:
    return os.name == "nt"


def _is_skippable_dest(rel: str) -> bool:
    return rel in (MANIFEST_FILENAME, LOCK_FILENAME)


def _walk_files(root: Path, rel_to: Path, *, skip_top_dirs: frozenset[str] = frozenset()) -> set[str]:
    out: set[str] = set()
    if not root.is_dir() or root.is_symlink():
        return out
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [
            name
            for name in dirnames
            if not (current == root and name in skip_top_dirs) and not (current / name).is_symlink()
        ]
        for name in filenames:
            path = current / name
            if path.is_file() and not path.is_symlink():
                out.add(path.relative_to(rel_to).as_posix())
    return out


def _has_any_regular_file(root: Path) -> bool:
    """Equivalent to ``bool(_walk_files(root, root))``, short-circuiting on the first regular file."""
    if not root.is_dir() or root.is_symlink():
        return False
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_file(follow_symlinks=False):
                        return True
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
        except OSError:
            continue
    return False


def _dir_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    if not root.is_dir():
        return digest.hexdigest()
    for rel, content in sorted(read_folder(root).items()):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(content).hexdigest().encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _parse_variant_suffix(rel: str) -> tuple[str, str | None]:
    """把 ``AGENTS.narration.md`` 拆成 (logical_rel="AGENTS.md", mode="narration")。"""
    path = PurePosixPath(rel)
    stem_parts = path.stem.rsplit(".", 1)
    if len(stem_parts) == 2 and stem_parts[1] in VALID_CONTENT_MODES:
        logical_name = stem_parts[0] + path.suffix
        return (path.parent / logical_name).as_posix(), stem_parts[1]
    return rel, None


def enumerate_profile_files(profile_dir: Path) -> set[str]:
    """profile 内所有源文件的 POSIX 相对路径集合（含 AGENTS.<mode>.md 变体与 .agents/**）。"""
    files: set[str] = set()
    if profile_dir.is_dir():
        for p in profile_dir.iterdir():
            if not p.is_file():
                continue
            logical, _ = _parse_variant_suffix(p.name)
            if logical == _PROFILE_TOP_FILE:
                files.add(p.name)
    files |= _walk_files(profile_dir / _PROFILE_TREE_ROOT, profile_dir)
    return files


def resolve_profile_files_for_mode(
    profile_dir: Path,
    content_mode: ContentMode,
) -> dict[str, str]:
    """把 profile 端文件树投影成 ``{logical_rel: source_rel}`` 映射。"""
    if content_mode not in VALID_CONTENT_MODES:
        raise ValueError(f"content_mode must be one of {VALID_CONTENT_MODES}, got {content_mode!r}")

    profile_files = enumerate_profile_files(profile_dir)

    variants: dict[str, dict[str, str]] = {}
    commons: dict[str, str] = {}
    for src in profile_files:
        logical, mode = _parse_variant_suffix(src)
        if mode is None:
            commons[logical] = src
        else:
            variants.setdefault(logical, {})[mode] = src

    collisions = set(commons) & set(variants)
    if collisions:
        sample = sorted(collisions)[0]
        raise ProfileMisconfiguredError(
            f"profile has both common and variant for {sample!r}; remove one. all collisions: {sorted(collisions)}"
        )

    for logical, by_mode in variants.items():
        missing = VALID_CONTENT_MODES - set(by_mode)
        if missing:
            raise ProfileMisconfiguredError(
                f"profile variant {logical!r} missing variant for mode(s): {sorted(missing)}; "
                f"all variants of a logical file must exist together"
            )

    mapping: dict[str, str] = dict(commons)
    for logical, by_mode in variants.items():
        mapping[logical] = by_mode[content_mode]
    return mapping


@contextlib.contextmanager
def _project_lock(project_dir: Path):
    """Project-scoped sync file lock using O_NOFOLLOW when available."""
    lock_path = project_dir / LOCK_FILENAME
    if lock_path.is_symlink():
        raise ValueError(f"lock path is a symlink, refusing: {lock_path}")
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY | o_nofollow, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ValueError(f"lock path is a symlink, refusing: {lock_path}") from e
        raise
    f = os.fdopen(fd, "wb")
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    try:
        while True:
            try:
                portalocker.lock(f, portalocker.LOCK_EX | portalocker.LOCK_NB)
                break
            except portalocker.AlreadyLocked, portalocker.LockException:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        try:
            yield
        finally:
            portalocker.unlock(f)
    finally:
        f.close()


def _ensure_dest_within(project_dir: Path, rel: str) -> Path:
    try:
        return safe_join(project_dir, rel, allow_base=True)
    except PathTraversalError as exc:
        raise ValueError(f"dest path escapes project_dir: {rel!r}") from exc


def _normalize_profile_rel_path(rel: object) -> str:
    if not isinstance(rel, str) or rel == "":
        raise ValueError(f"Invalid profile sync path: {rel!r}")
    pp = PurePosixPath(rel)
    if pp.is_absolute() or ".." in pp.parts:
        raise ValueError(f"Invalid profile sync path: {rel!r}")
    out = pp.as_posix()
    if _is_skippable_dest(out):
        raise ValueError(f"Path not eligible for profile sync: {rel!r}")
    return out


def enumerate_dest_files(project_dir: Path, *, exclude_skills: bool = False) -> set[str]:
    """项目内 ``.agents/**`` + ``AGENTS.md`` 集合，跳过 manifest、锁文件与符号链接。"""
    files: set[str] = set()
    dest_top = project_dir / _PROFILE_TOP_FILE
    if dest_top.is_file() and not dest_top.is_symlink():
        files.add(_PROFILE_TOP_FILE)
    dest_tree = project_dir / _PROFILE_TREE_ROOT
    if dest_tree.is_symlink():
        raise ValueError(f"profile tree is a symlink, refusing to enumerate: {dest_tree}")
    skip_dirs = frozenset({_SKILLS_SUBDIR}) if exclude_skills else frozenset()
    files |= _walk_files(dest_tree, project_dir, skip_top_dirs=skip_dirs)
    return files


def _enumerate_dest_symlinks(project_dir: Path) -> set[str]:
    """Return canonical profile symlink entries without traversing directory targets."""
    links: set[str] = set()
    dest_top = project_dir / _PROFILE_TOP_FILE
    if dest_top.is_symlink():
        links.add(_PROFILE_TOP_FILE)

    dest_tree = project_dir / _PROFILE_TREE_ROOT
    if not dest_tree.is_dir() or dest_tree.is_symlink():
        return links
    for dirpath, dirnames, filenames in os.walk(dest_tree, followlinks=False):
        for name in (*dirnames, *filenames):
            path = Path(dirpath) / name
            if path.is_symlink():
                links.add(path.relative_to(project_dir).as_posix())
    return links


def _is_windows_junction(path: Path) -> bool:
    """Detect whether ``path`` is an NTFS directory junction / reparse point."""
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if path.is_junction():
        return True
    file_attributes = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse_flag and (file_attributes & reparse_flag) and not path.is_symlink())


def _decode_windows_console(data: bytes) -> str:
    encoding = "oem" if os.name == "nt" else "utf-8"
    return data.decode(encoding, errors="replace").strip()


def _create_windows_junction(source: Path, target: Path) -> None:
    """Create an NTFS directory junction without requiring admin or Developer Mode."""
    comspec = os.environ.get("COMSPEC") or shutil.which("cmd")
    if not comspec:
        raise OSError("cmd.exe not found for NTFS junction creation")
    result = subprocess.run(
        [comspec, "/c", "mklink", "/J", str(target), str(source.resolve())],
        capture_output=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = _decode_windows_console(result.stderr) or _decode_windows_console(result.stdout)
        raise OSError(detail or f"mklink /J exited {result.returncode}")


def _remove_windows_junction(target: Path) -> None:
    os.rmdir(target)


def _create_posix_symlink(rel_target: str, link_path: Path) -> None:
    os.symlink(rel_target, link_path, target_is_directory=True)


def _copy_clean_skill(source: Path, target: Path) -> None:
    replace_folder(target, read_folder(source))


@dataclasses.dataclass(frozen=True)
class SkillProjectionAdapter:
    """Explicit platform seam for skill directory projection (symlink / NTFS junction / copy)."""

    is_windows: Callable[[], bool] = _is_windows
    create_windows_junction: Callable[[Path, Path], None] = _create_windows_junction
    remove_windows_junction: Callable[[Path], None] = _remove_windows_junction
    is_windows_junction: Callable[[Path], bool] = _is_windows_junction
    create_posix_symlink: Callable[[str, Path], None] = _create_posix_symlink
    copy_tree: Callable[[Path, Path], object] = _copy_clean_skill


DEFAULT_PROJECTION_ADAPTER = SkillProjectionAdapter()


def _copy_skill_tree(source: Path, target: Path, adapter: SkillProjectionAdapter = DEFAULT_PROJECTION_ADAPTER) -> str:
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        prepared = Path(staging) / "new"
        previous = Path(staging) / "previous"
        adapter.copy_tree(source, prepared)
        digest = _dir_sha256(prepared)
        has_previous = os.path.lexists(target)
        if has_previous:
            target.rename(previous)
        try:
            prepared.rename(target)
        except OSError:
            if has_previous:
                previous.rename(target)
            raise
        return digest


def _create_skill_projection(
    source: Path,
    target: Path,
    rel_link_target: str,
    adapter: SkillProjectionAdapter = DEFAULT_PROJECTION_ADAPTER,
) -> dict[str, str]:
    """Project one skill directory to ``.claude/skills/<name>`` with automatic copy fallback."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if adapter.is_windows():
        try:
            adapter.create_windows_junction(source, target)
            return {"mode": "junction"}
        except OSError as exc:
            logger.info("Windows junction failed for %s (%s); falling back to copy", target, exc)
            return {"mode": "copy", "sha256": _copy_skill_tree(source, target, adapter)}
    try:
        adapter.create_posix_symlink(rel_link_target, target)
        return {"mode": "symlink"}
    except OSError as exc:
        logger.info("POSIX symlink failed for %s (%s); falling back to copy", target, exc)
        return {"mode": "copy", "sha256": _copy_skill_tree(source, target, adapter)}


def _prune_empty_dirs(start: Path, *, stop_at: Path) -> None:
    current = start
    while current != stop_at and current.is_relative_to(stop_at):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _canonical_skill_names(project_dir: Path, *, known_nonempty: set[str] | None = None) -> list[str]:
    skills_dir = project_dir / _PROFILE_TREE_ROOT / _SKILLS_SUBDIR
    if not skills_dir.is_dir() or skills_dir.is_symlink():
        return []
    names: list[str] = []
    with os.scandir(skills_dir) as it:
        for entry in it:
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            if (known_nonempty is not None and entry.name in known_nonempty) or _has_any_regular_file(Path(entry.path)):
                names.append(entry.name)
    names.sort()
    return names


def _sync_claude_projection(
    project_dir: Path,
    manifest: Manifest,
    adapter: SkillProjectionAdapter = DEFAULT_PROJECTION_ADAPTER,
    *,
    known_nonempty_skills: set[str] | None = None,
) -> None:
    """Project canonical ``.agents/skills/*`` and ``AGENTS.md`` to Claude Code compatibility paths."""
    canonical_skills = set(_canonical_skill_names(project_dir, known_nonempty=known_nonempty_skills))
    claude_root = project_dir / _LEGACY_TREE_ROOT
    claude_skills = claude_root / _SKILLS_SUBDIR

    projection_owned = not claude_root.is_symlink() and not claude_skills.is_symlink()

    for stale_name in sorted(set(manifest.projections) - canonical_skills):
        entry = manifest.projections.pop(stale_name)
        if not projection_owned or stale_name in {"", ".", ".."} or Path(stale_name).name != stale_name:
            continue
        target = claude_skills / stale_name
        mode = entry.get("mode")
        if mode == "symlink" and target.is_symlink():
            target.unlink()
        elif mode == "junction" and adapter.is_windows_junction(target):
            with contextlib.suppress(OSError):
                adapter.remove_windows_junction(target)
        elif (
            mode == "copy"
            and target.is_dir()
            and not target.is_symlink()
            and _dir_sha256(target) == entry.get("sha256")
        ):
            shutil.rmtree(target)
        _prune_empty_dirs(claude_skills, stop_at=project_dir)

    if projection_owned:
        for skill_name in sorted(canonical_skills):
            source = project_dir / _PROFILE_TREE_ROOT / _SKILLS_SUBDIR / skill_name
            target = claude_skills / skill_name
            rel_link_target = os.path.join("..", "..", _PROFILE_TREE_ROOT, _SKILLS_SUBDIR, skill_name)
            recorded = manifest.projections.get(skill_name)

            if adapter.is_windows_junction(target):
                if target.resolve() == source.resolve():
                    manifest.projections[skill_name] = {"mode": "junction"}
                elif recorded is not None:
                    with contextlib.suppress(OSError):
                        adapter.remove_windows_junction(target)
                    manifest.projections[skill_name] = _create_skill_projection(
                        source, target, rel_link_target, adapter
                    )
                continue

            if target.is_symlink():
                try:
                    current_target = os.readlink(target)
                except OSError:
                    current_target = ""
                if current_target == rel_link_target:
                    manifest.projections[skill_name] = {"mode": "symlink"}
                elif recorded is not None:
                    target.unlink()
                    manifest.projections[skill_name] = _create_skill_projection(
                        source, target, rel_link_target, adapter
                    )
                continue

            if target.exists():
                if recorded is not None and recorded.get("mode") == "copy" and target.is_dir():
                    source_digest = _dir_sha256(source)
                    dest_digest = _dir_sha256(target)
                    if dest_digest == source_digest:
                        manifest.projections[skill_name] = {"mode": "copy", "sha256": source_digest}
                    elif dest_digest == recorded.get("sha256"):
                        manifest.projections[skill_name] = {
                            "mode": "copy",
                            "sha256": _copy_skill_tree(source, target, adapter),
                        }
                continue

            try:
                manifest.projections[skill_name] = _create_skill_projection(source, target, rel_link_target, adapter)
            except OSError as exc:
                logger.warning("skill projection skip %s: %s", skill_name, exc)

    agents_md = project_dir / _PROFILE_TOP_FILE
    claude_md = project_dir / _LEGACY_TOP_FILE
    if agents_md.is_file() and not agents_md.is_symlink():
        if not claude_md.exists() and not claude_md.is_symlink():
            claude_md.write_text(CLAUDE_BRIDGE_CONTENT, encoding="utf-8")
    elif claude_md.is_file() and not claude_md.is_symlink():
        try:
            if claude_md.read_text(encoding="utf-8") == CLAUDE_BRIDGE_CONTENT:
                claude_md.unlink()
        except OSError, UnicodeError:
            pass


def refresh_relocated_skill_projections(project_dir: Path) -> None:
    """Repair absolute Windows junctions after their project directory moves."""
    adapter = DEFAULT_PROJECTION_ADAPTER
    if not adapter.is_windows():
        return
    with _project_lock(project_dir):
        loaded = load_manifest(project_dir)
        if loaded is None:
            return
        manifest, original_bytes = loaded
        if any(entry.get("mode") == "junction" for entry in manifest.projections.values()):
            _sync_claude_projection(project_dir, manifest, adapter)
            save_manifest(project_dir, manifest, original_bytes)


@dataclasses.dataclass
class Manifest:
    schema_version: int
    profile_id: str
    entries: dict[str, dict]
    content_mode: ContentMode | None = None
    projections: dict[str, dict[str, str]] = dataclasses.field(default_factory=dict)
    skills: dict[str, dict[str, str]] = dataclasses.field(default_factory=dict)

    @classmethod
    def empty(cls) -> Manifest:
        return cls(
            schema_version=MANIFEST_SCHEMA_VERSION,
            profile_id=EXPECTED_PROFILE_ID,
            entries={},
        )

    def to_jsonable(self) -> dict:
        data: dict = {
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "entries": dict(sorted(self.entries.items())),
        }
        if self.content_mode is not None:
            data["content_mode"] = self.content_mode
        if self.skills:
            data["skills"] = self.skills
        if self.projections:
            data["projections"] = dict(sorted(self.projections.items()))
        return data

    def normalized_bytes(self) -> bytes:
        """deterministic 序列化：sort_keys + indent + UTF-8，用于 diff 友好 + 写前比对。"""
        return json.dumps(
            self.to_jsonable(),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")


def _parse_manifest_entries(entries: object, path: Path) -> dict[str, dict] | None:
    if not isinstance(entries, dict):
        return None
    for key, entry in entries.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            logger.warning("manifest %s has malformed entry %r, will reset", path, key)
            return None
        source = entry.get("source")
        if source == "profile":
            if not isinstance(entry.get("sha256"), str):
                logger.warning("manifest %s entry %s missing sha256, will reset", path, key)
                return None
        elif source != "tombstone":
            logger.warning("manifest %s entry %s unknown source=%r, will reset", path, key, source)
            return None
    return cast(dict[str, dict], entries)


def _parse_projections(raw: object, path: Path) -> dict[str, dict[str, str]] | None:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning("manifest %s invalid projections, will reset", path)
        return None
    out: dict[str, dict[str, str]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            logger.warning("manifest %s malformed projection %r, will reset", path, key)
            return None
        mode = value.get("mode")
        if not isinstance(mode, str) or mode not in {"symlink", "junction", "copy"}:
            logger.warning("manifest %s unknown projection mode %r, will reset", path, mode)
            return None
        item: dict[str, str] = {"mode": mode}
        if mode == "copy":
            sha = value.get("sha256")
            if not isinstance(sha, str):
                logger.warning("manifest %s copy projection %r missing sha256, will reset", path, key)
                return None
            item["sha256"] = sha
        out[key] = item
    return out


def _load_raw_manifest(project_dir: Path) -> tuple[Manifest, bytes] | None:
    path = project_dir / MANIFEST_FILENAME
    if path.is_symlink():
        logger.warning("manifest %s is a symlink, refusing to follow; will reset", path)
        return None
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("manifest %s corrupt, will reset", path)
        return None
    if not isinstance(data, dict):
        return None
    schema_version = data.get("schema_version")
    if schema_version not in (MANIFEST_SCHEMA_VERSION, _LEGACY_MANIFEST_SCHEMA_VERSION):
        logger.info("manifest %s schema_version mismatch, will reset", path)
        return None
    if data.get("profile_id") != EXPECTED_PROFILE_ID:
        logger.info("manifest %s profile_id mismatch, will reset", path)
        return None
    entries = _parse_manifest_entries(data.get("entries"), path)
    if entries is None:
        return None
    projections = _parse_projections(data.get("projections"), path)
    if projections is None:
        return None
    skills = data.get("skills", {})
    if not isinstance(skills, dict) or any(
        not valid_name(name)
        or not isinstance(entry, dict)
        or entry.get("scope") not in ("builtin", "global", "project")
        or not isinstance(entry.get("hash"), str)
        for name, entry in skills.items()
    ):
        return None
    raw_mode = data.get("content_mode")
    content_mode: ContentMode | None
    if raw_mode is None:
        content_mode = None
    elif isinstance(raw_mode, str) and raw_mode in VALID_CONTENT_MODES:
        content_mode = cast(ContentMode, raw_mode)
    else:
        logger.warning("manifest %s invalid content_mode=%r, will reset", path, raw_mode)
        return None
    return (
        Manifest(
            schema_version=schema_version,
            profile_id=data["profile_id"],
            entries=entries,
            content_mode=content_mode,
            projections=projections,
            skills=skills,
        ),
        raw,
    )


def load_manifest(project_dir: Path) -> tuple[Manifest, bytes] | None:
    """读当前版本的 manifest 并返回 ``(manifest, raw_bytes)``。"""
    loaded = _load_raw_manifest(project_dir)
    if loaded is None:
        return None
    manifest, raw = loaded
    if manifest.schema_version != MANIFEST_SCHEMA_VERSION:
        return None
    return manifest, raw


def _migrate_v1_to_v2(project_dir: Path, legacy: Manifest, original_bytes: bytes, stats: dict) -> Manifest:
    """One-time cleanup of unmodified legacy ``.claude/`` built-in files; preserves customizations & tombstones."""
    migrated = Manifest.empty()
    migrated.content_mode = legacy.content_mode
    legacy_skills_prefix = f"{_LEGACY_TREE_ROOT}/{_SKILLS_SUBDIR}/"

    def _mapped_v2_path(rel: str) -> str | None:
        if rel.startswith(legacy_skills_prefix):
            return f"{_PROFILE_TREE_ROOT}/{_SKILLS_SUBDIR}/" + rel.removeprefix(legacy_skills_prefix)
        if rel == _LEGACY_TOP_FILE:
            return _PROFILE_TOP_FILE
        return None

    def _legacy_skill_dir(rel: str) -> str | None:
        if not rel.startswith(legacy_skills_prefix):
            return None
        return rel.removeprefix(legacy_skills_prefix).split("/", 1)[0]

    present: dict[str, Path] = {}
    customized_skills = {
        skill
        for rel in _unmanaged_claude_files(project_dir, {}) - legacy.entries.keys()
        if (skill := _legacy_skill_dir(rel)) is not None
    }
    for rel, entry in legacy.entries.items():
        if entry.get("source") != "profile":
            continue
        if rel != _LEGACY_TOP_FILE and not rel.startswith(f"{_LEGACY_TREE_ROOT}/"):
            continue
        try:
            dest = _ensure_dest_within(project_dir, rel)
        except ValueError:
            continue
        if dest != project_dir.resolve() / rel:
            continue
        if not dest.is_file():
            mapped = _mapped_v2_path(rel)
            if mapped is not None and not entry.get("cleanup_pending"):
                migrated.entries[mapped] = _tombstone_entry()
            continue
        present[rel] = dest
        skill_dir = _legacy_skill_dir(rel)
        if skill_dir is not None and sha256_file(dest) != entry.get("sha256"):
            customized_skills.add(skill_dir)

    cleanup: list[Path] = []
    for rel, entry in sorted(legacy.entries.items()):
        if entry.get("source") == "tombstone":
            mapped = _mapped_v2_path(rel)
            if mapped is not None:
                migrated.entries[mapped] = dict(entry)
            continue

        dest = present.get(rel)
        if dest is None:
            continue
        if _legacy_skill_dir(rel) in customized_skills:
            stats["user_modified"] += 1
            continue
        if sha256_file(dest) == entry.get("sha256"):
            entry["cleanup_pending"] = True
            cleanup.append(dest)
        else:
            stats["user_modified"] += 1

    if cleanup:
        save_manifest(project_dir, legacy, original_bytes)
        for dest in cleanup:
            dest.unlink()
            _prune_empty_dirs(dest.parent, stop_at=project_dir)
            stats["pruned"] += 1
            stats["legacy_cleaned"] += 1

    return migrated


def save_manifest(
    project_dir: Path,
    manifest: Manifest,
    original_bytes: bytes | None = None,
) -> bool:
    """原子写 + in-memory 写前比对。返回是否实际写盘。"""
    new_bytes = manifest.normalized_bytes()
    if original_bytes is not None and new_bytes == original_bytes:
        return False
    path = project_dir / MANIFEST_FILENAME
    parent = path.parent
    fd, tmp_str = tempfile.mkstemp(prefix=MANIFEST_FILENAME + ".", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new_bytes)
        os.replace(tmp_str, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_str)
        raise
    return True


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _profile_active_entry(sha: str, size: int) -> dict:
    return {"sha256": sha, "size": size, "source": "profile"}


def _tombstone_entry() -> dict:
    return {"source": "tombstone", "deleted_at": _now_iso()}


def _safe_unlink_if_file(path: Path) -> None:
    if path.is_file() and not path.is_symlink():
        path.unlink()


def _safe_copy(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_dir() and not dest.is_symlink():
        raise ValueError(f"dest is a directory, refusing copy: {dest}")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        shutil.copy2(source, tmp_path)
        os.replace(tmp_path, dest)
    finally:
        tmp_path.unlink(missing_ok=True)


def _new_stats() -> dict:
    return {
        "created": 0,
        "repaired": 0,
        "skipped": 0,
        "errors": 0,
        "upgraded": 0,
        "user_modified": 0,
        "user_only": 0,
        "pruned": 0,
        "orphaned": 0,
        "deleted_user": 0,
        "tombstoned": 0,
        "unchanged": 0,
        "collision": 0,
        "legacy_cleaned": 0,
    }


def _unmanaged_claude_files(project_dir: Path, projections: dict[str, dict[str, str]]) -> set[str]:
    """Return user-owned real files under ``CLAUDE.md`` or ``.claude/`` (excluding managed links/bridge/copies)."""
    out: set[str] = set()
    claude_md = project_dir / _LEGACY_TOP_FILE
    if claude_md.is_file() and not claude_md.is_symlink():
        try:
            if claude_md.read_text(encoding="utf-8") != CLAUDE_BRIDGE_CONTENT:
                out.add(_LEGACY_TOP_FILE)
        except OSError, UnicodeError:
            out.add(_LEGACY_TOP_FILE)

    claude_root = project_dir / _LEGACY_TREE_ROOT
    if not claude_root.is_dir() or claude_root.is_symlink():
        return out
    for dirpath, dirnames, filenames in os.walk(claude_root, followlinks=False):
        current = Path(dirpath)
        kept_dirs: list[str] = []
        for name in dirnames:
            child = current / name
            if child.is_symlink() or _is_windows_junction(child):
                continue
            if current == claude_root / _SKILLS_SUBDIR:
                proj = projections.get(name)
                if proj is not None and proj.get("mode") == "copy" and _dir_sha256(child) == proj.get("sha256"):
                    continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in filenames:
            path = current / name
            if path.is_file() and not path.is_symlink():
                out.add(path.relative_to(project_dir).as_posix())
    return out


def _trash_discarded_files(
    profile_dir: Path,
    project_dir: Path,
    mapping: dict[str, str],
    projections: dict[str, dict[str, str]],
) -> None:
    """重置会丢掉的文件（项目独有的、内容与内置 profile 不同的）先成为一条删除记录。"""
    discarded: list[str] = []
    top = project_dir / _PROFILE_TOP_FILE
    candidates = [top] if top.is_file() and not top.is_symlink() else []
    tree = project_dir / _PROFILE_TREE_ROOT
    if tree.is_dir() and not tree.is_symlink():
        for dirpath, dirnames, filenames in os.walk(tree, followlinks=False):
            dirnames[:] = [name for name in dirnames if not (Path(dirpath) / name).is_symlink()]
            candidates.extend(Path(dirpath) / name for name in filenames)
    for path in candidates:
        rel = path.relative_to(project_dir).as_posix()
        if rel.startswith(SKILL_PREFIX) or path.is_symlink() or not path.is_file():
            continue
        source = profile_dir / mapping[rel] if rel in mapping else None
        if source is None or not source.is_file() or sha256_file(source) != sha256_file(path):
            discarded.append(rel)

    discarded.extend(sorted(_unmanaged_claude_files(project_dir, projections)))
    if not discarded:
        return
    with project_metadata_lock(project_dir):
        project_trash.record_deletion(
            project_dir, {"kind": "agent_profile", "path": _PROFILE_TREE_ROOT}, sorted(set(discarded))
        )


def _remove_path_for_reset(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif _is_windows_junction(path):
        _remove_windows_junction(path)
    elif path.is_file():
        path.unlink()
    elif path.is_dir():
        for dirpath, dirnames, _filenames in os.walk(path, followlinks=False):
            for name in list(dirnames):
                child = Path(dirpath) / name
                if child.is_symlink():
                    child.unlink()
                    dirnames.remove(name)
                elif _is_windows_junction(child):
                    _remove_windows_junction(child)
                    dirnames.remove(name)
        shutil.rmtree(path)


def _apply_decision(
    profile_dir: Path,
    project_dir: Path,
    rel: str,
    source_rel: str,
    p_exists: bool,
    d_exists: bool,
    m: dict | None,
    manifest: Manifest,
    stats: dict,
    *,
    p_meta: tuple[str, int] | None = None,
) -> None:
    if m is None:
        m_kind = "none"
    elif m.get("source") == "tombstone":
        m_kind = "tombstone"
    else:
        m_kind = "active"

    p = profile_dir / source_rel
    d = project_dir / rel
    if p_exists:
        if p_meta is not None:
            p_hash, p_size = p_meta
        else:
            p_hash = sha256_file(p)
            p_size = p.stat().st_size
    else:
        p_hash = ""
        p_size = 0
    d_hash: str | None = sha256_file(d) if d_exists else None
    m_hash: str | None = m.get("sha256") if (m_kind == "active" and m is not None) else None

    match (p_exists, d_exists, m_kind):
        case (True, False, "none"):
            _safe_copy(p, d)
            manifest.entries[rel] = _profile_active_entry(p_hash, p_size)
            stats["created"] += 1
        case (True, False, "active"):
            manifest.entries[rel] = _tombstone_entry()
            stats["deleted_user"] += 1
            stats["skipped"] += 1
        case (True, True, "active"):
            if d_hash == p_hash and m_hash == p_hash:
                stats["unchanged"] += 1
                stats["skipped"] += 1
            elif d_hash == m_hash:
                _safe_copy(p, d)
                manifest.entries[rel] = _profile_active_entry(p_hash, p_size)
                stats["upgraded"] += 1
                stats["repaired"] += 1
            elif d_hash == p_hash:
                manifest.entries[rel] = _profile_active_entry(p_hash, p_size)
                stats["unchanged"] += 1
                stats["skipped"] += 1
            else:
                stats["user_modified"] += 1
                stats["skipped"] += 1
        case (False, True, "active"):
            if d_hash == m_hash:
                _safe_unlink_if_file(d)
                _prune_empty_dirs(d.parent, stop_at=project_dir)
                manifest.entries[rel] = _tombstone_entry()
                stats["pruned"] += 1
                stats["repaired"] += 1
            else:
                stats["orphaned"] += 1
                stats["skipped"] += 1
        case (False, True, "none"):
            stats["user_only"] += 1
            stats["skipped"] += 1
        case (_, True, "tombstone"):
            manifest.entries.pop(rel, None)
            stats["user_only"] += 1
            stats["skipped"] += 1
        case (_, False, "tombstone"):
            stats["tombstoned"] += 1
            stats["skipped"] += 1
        case (False, False, "active"):
            manifest.entries[rel] = _tombstone_entry()
            stats["pruned"] += 1
            stats["repaired"] += 1
        case (True, True, "none"):
            if d_hash == p_hash:
                manifest.entries[rel] = _profile_active_entry(p_hash, p_size)
            stats["collision"] += 1
            stats["skipped"] += 1
        case _:
            raise NotImplementedError(f"unreachable case: {p_exists=} {d_exists=} {m_kind=}")


def _upgrade_skill_entries(project: Path, manifest: Manifest) -> None:
    """Only prior file baselines establish ownership when upgrading an older profile."""
    groups: dict[str, dict[str, dict]] = {}
    for rel in list(manifest.entries):
        if rel.startswith(SKILL_PREFIX):
            name, _, child = rel.removeprefix(SKILL_PREFIX).partition("/")
            if valid_name(name) and child:
                groups.setdefault(name, {})[child] = manifest.entries.pop(rel)
    for name, entries in groups.items():
        if name in manifest.skills:
            continue
        path = checked_path(project, ".agents", "skills", name)
        files = read_folder(path) if path.is_dir() else {}
        tracked = {rel: entry["sha256"] for rel, entry in entries.items() if entry["source"] == "profile"}
        if "SKILL.md" not in tracked and files:
            continue
        clean = {rel: hashlib.sha256(data).hexdigest() for rel, data in files.items()} == tracked
        manifest.skills[name] = {"scope": "builtin", "hash": own_hash(files) if clean and files else "legacy"}


_CLI_FIELDS = ("source", "sourceType", "computedHash")


def _cli_entry(skill: Skill) -> dict[str, str]:
    source = skill.entry.get("source", skill.name)
    kind = skill.entry.get("sourceType", "local")
    if kind in {"zip", "market"} or (kind == "local" and source == skill.name):
        # Web-authored and uploaded skills have no external directory to restore from.
        source = f"./.arcreel/skills/{skill.name}"
        kind = "local"
    return {"source": source, "sourceType": kind, "computedHash": skill.entry.get("computedHash") or skill.digest}


def _reconcile_cli_skills(project: Path, manifest: Manifest) -> bool:
    """Only changes to the last published CLI lock can claim or retire a projection."""
    _upgrade_skill_entries(project, manifest)
    if not checked_path(project, LOCK).is_file():
        return False
    external = read_lock(project)["skills"]
    root = checked_path(project, ".agents", "skills")
    portable = project_skills_dir(project)
    lock = read_lock(portable)
    changed = False
    for name in sorted(external.keys() | manifest.skills.keys()):
        if not valid_name(name):
            continue
        before = manifest.skills.get(name, {})
        entry = external.get(name)
        path = checked_path(root, name)
        if entry is None:
            # A missing runtime directory alone may be a local customization.
            if before.get("scope") != "project" or "computedHash" not in before or path.exists():
                continue
            target = checked_path(portable, name)
            if target.is_dir():
                backup_project_skill(project, target)
                replace_folder(target, {})
            lock["skills"].pop(name, None)
            del manifest.skills[name]
            changed = True
            continue
        if not path.is_dir() or all(before.get(key) == entry.get(key) for key in _CLI_FIELDS):
            continue
        files = read_folder(path)
        if "SKILL.md" not in files:
            continue
        digest = own_hash(files)
        if (
            before
            and before.get("scope") != "project"
            and (before["hash"] == digest or entry.get("computedHash") != digest)
        ):
            continue
        target = checked_path(portable, name)
        if not target.is_dir() or read_folder(target) != files:
            backup_project_skill(project, target)
            replace_folder(target, files)
        lock["skills"][name] = entry
        key = f"project:{name}"
        if key in lock.get("disabled", []):
            lock["disabled"].remove(key)
        manifest.skills[name] = {
            "scope": "project",
            "hash": digest,
            **{key: entry[key] for key in _CLI_FIELDS if key in entry},
        }
        changed = True
    if changed:
        save_lock(portable, lock)
    return changed


def _reconcile_runtime_skills(
    project: Path,
    manifest: Manifest,
    reset: set[str] | None = None,
    *,
    reconciled_files: dict[str, tuple[Files, str]] | None = None,
) -> bool:
    changed = _reconcile_cli_skills(project, manifest)
    root = checked_path(project, ".agents", "skills")
    if not root.is_dir():
        return changed
    portable = project_skills_dir(project)
    lock = read_lock(portable)
    adopted = False
    with os.scandir(root) as it:
        entries = sorted(it, key=lambda e: e.name)
    for dir_entry in entries:
        name = dir_entry.name
        if not valid_name(name) or not dir_entry.is_dir() or (reset and name in reset):
            continue
        before = manifest.skills.get(name)
        entry = lock["skills"].get(name, {})
        if before and (before["scope"] != "project" or entry.get("sourceType") != "local"):
            continue
        path = Path(dir_entry.path)
        target = checked_path(portable, name)
        if before is None and (entry or f"project:{name}" in lock.get("disabled", [])):
            continue
        try:
            files, digest = read_folder_with_hash(path)
            skill = skill_with_digest(name, files, "project", entry, digest)
            if before and skill.digest == before["hash"]:
                if reconciled_files is not None:
                    reconciled_files[name] = (files, digest)
                continue
            skill.metadata()
            baseline = read_folder_with_hash(target)[1] if target.exists() else None
        except ValueError, OSError, RecursionError:
            # Leave partial writes and invalid packages alone until the next sync.
            continue
        if baseline != skill.digest:
            if baseline is not None and (before is None or baseline != before["hash"]):
                # Preserve an unrelated directory or independent edits to the portable copy.
                continue
            replace_folder(target, skill.files)
        lock["skills"][name] = {
            **entry,
            "sourceType": "local",
            "source": entry.get("source") or name,
            "computedHash": skill.digest,
            "ownHash": skill.digest,
        }
        manifest.skills[name] = {**(before or {}), "scope": "project", "hash": skill.digest}
        adopted = True
    if adopted:
        save_lock(portable, lock)
    return changed or adopted


def reconcile_cli_skills_for_export(project: Path) -> None:
    """Capture CLI changes without refreshing unrelated runtime files during export."""
    with _project_lock(project):
        manifest, original = _load_raw_manifest(project) or (Manifest.empty(), None)
        if _reconcile_runtime_skills(project, manifest):
            save_manifest(project, manifest, original)


def _publish_cli_lock(project: Path, manifest: Manifest, desired: dict[str, Skill]) -> None:
    entries = {}
    for name, record in manifest.skills.items():
        if record["scope"] != "project":
            continue
        skill = desired.get(name)
        if not skill or skill.scope != "project" or not checked_path(project, ".agents", "skills", name).is_dir():
            for key in _CLI_FIELDS:
                record.pop(key, None)
            continue
        entries[name] = _cli_entry(skill)
        record.update(entries[name])
    path = checked_path(project, LOCK)
    if not entries:
        if path.exists():
            path.unlink(missing_ok=True)
        return
    data = {"version": 2, "skills": entries}
    if not path.exists() or read_lock(project) != data:
        save_lock(project, data)


@dataclasses.dataclass(frozen=True)
class SyncedSkillsView:
    """In-memory snapshot of catalog and projected runtime skills captured during ``sync_profile_to_project``."""

    catalog: Catalog
    manifest_skills: dict[str, dict[str, str]]
    projected_files: dict[str, tuple[Files, str]]


_sync_view_capture = threading.local()


@contextlib.contextmanager
def capture_synced_skills_view() -> Generator[list[SyncedSkillsView]]:
    """Capture the ``SyncedSkillsView`` produced by ``sync_profile_to_project`` on this thread."""
    bucket: list[SyncedSkillsView] = []
    prev = getattr(_sync_view_capture, "bucket", None)
    _sync_view_capture.bucket = bucket
    try:
        yield bucket
    finally:
        _sync_view_capture.bucket = prev


def _sync_skills(
    project: Path,
    manifest: Manifest,
    desired: dict[str, Skill],
    stats: dict,
    reset: set[str] | None = None,
    *,
    reconciled_files: dict[str, tuple[Files, str]] | None = None,
    projected_files: dict[str, tuple[Files, str]] | None = None,
    known_nonempty: set[str] | None = None,
) -> None:
    root = checked_path(project, ".agents", "skills")
    for name in sorted(manifest.skills.keys() | desired.keys()):
        if not valid_name(name):
            checked_path(root, name)
        path = root / name
        st: os.stat_result | None = None
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or (os.name == "nt" and path.is_junction()):
                raise ValueError("Skill links are not allowed")
            exists = True
        except FileNotFoundError:
            exists = False
        before = manifest.skills.get(name)
        skill = desired.get(name)
        if before is None and exists:
            stats["user_only"] += 1
            continue
        if exists:
            if reconciled_files is not None and name in reconciled_files:
                current, digest = reconciled_files[name]
            else:
                current, digest = read_folder_with_hash(path, root_checked=True, root_st=st)
        else:
            current, digest = {}, own_hash({})
        if before and before["hash"] != digest:
            if not reset or name not in reset:
                stats["user_modified"] += 1
                if projected_files is not None and exists:
                    projected_files[name] = (current, digest)
                if known_nonempty is not None and current:
                    known_nonempty.add(name)
                continue
            backup_project_skill(project, path)
            exists = path.exists()
        if skill is None:
            if exists:
                replace_folder(path, {})
                stats["pruned"] += 1
            del manifest.skills[name]
            continue
        if not exists or digest != skill.digest or (before and before["hash"] != digest):
            replace_folder(path, skill.files)
            stats["upgraded" if exists else "created"] += 1
            final_files, final_digest = skill.files, skill.digest
        else:
            final_files, final_digest = current, digest
        manifest.skills[name] = {"scope": skill.scope, "hash": skill.digest}
        if projected_files is not None:
            projected_files[name] = (final_files, final_digest)
        if known_nonempty is not None and final_files:
            known_nonempty.add(name)
    _publish_cli_lock(project, manifest, desired)


def backup_project_skill(project: Path, path: Path) -> None:
    if not path.is_dir():
        return
    relative = path.relative_to(project).as_posix()
    files = [f"{relative}/{rel}" for rel in read_folder(path)]
    if files:
        with project_metadata_lock(project):
            project_trash.record_deletion(project, {"kind": "agent_profile", "path": relative}, files)


def _require_profile_mapping(profile_dir: Path, content_mode: ContentMode) -> dict[str, str]:
    if not profile_dir.exists():
        raise ProfileMissingError(f"Profile dir not found: {profile_dir}")
    mapping = resolve_profile_files_for_mode(profile_dir, content_mode)
    if not mapping:
        raise ProfileEmptyError(f"Profile dir empty, likely deploy misconfig: {profile_dir}")
    return mapping


@dataclasses.dataclass(frozen=True)
class PreparedProfile:
    """Pre-resolved profile mapping, non-skill file digests/sizes, and shared skill catalog for one content_mode."""

    profile_dir: Path
    content_mode: ContentMode
    global_skills_dir: Path
    mapping: dict[str, str]
    file_digests: dict[str, tuple[str, int]]
    shared_skills: SharedSkillSources


def prepare_profile_for_mode(
    profile_dir: Path,
    content_mode: ContentMode,
    global_skills_dir: Path,
) -> PreparedProfile:
    """Resolve and hash built-in + global profile inputs once for reuse across projects with the same content_mode."""
    mapping = _require_profile_mapping(profile_dir, content_mode)
    file_digests: dict[str, tuple[str, int]] = {}
    for rel, source_rel in mapping.items():
        if rel.startswith(SKILL_PREFIX):
            continue
        source_path = profile_dir / source_rel
        file_digests[rel] = (sha256_file(source_path), source_path.stat().st_size)
    shared_skills = load_shared_skill_sources(profile_dir, mapping, global_skills_dir)
    return PreparedProfile(
        profile_dir=profile_dir,
        content_mode=content_mode,
        global_skills_dir=global_skills_dir,
        mapping=mapping,
        file_digests=file_digests,
        shared_skills=shared_skills,
    )


def sync_profile_to_project(
    profile_dir: Path,
    project_dir: Path,
    content_mode: ContentMode,
    *,
    reset_skills: set[str] | None = None,
    projection_adapter: SkillProjectionAdapter = DEFAULT_PROJECTION_ADAPTER,
    prepared: PreparedProfile | None = None,
) -> dict:
    """profile → project_dir 物化主入口（.agents/skills/ + AGENTS.md + Claude 投影）。"""
    global_skills_dir = DataRootLayout.for_project_dir(project_dir).global_skills_dir
    if (
        prepared is not None
        and prepared.profile_dir == profile_dir
        and prepared.content_mode == content_mode
        and prepared.global_skills_dir == global_skills_dir
    ):
        mapping = prepared.mapping
        shared_skills: SharedSkillSources | None = prepared.shared_skills
        file_digests: dict[str, tuple[str, int]] = prepared.file_digests
    else:
        mapping = _require_profile_mapping(profile_dir, content_mode)
        shared_skills = None
        file_digests = {}

    project_dir.mkdir(parents=True, exist_ok=True)

    with _project_lock(project_dir):
        loaded = _load_raw_manifest(project_dir)
        manifest, original_bytes = loaded or (Manifest.empty(), None)
        stats = _new_stats()
        if original_bytes is not None and manifest.schema_version == _LEGACY_MANIFEST_SCHEMA_VERSION:
            manifest = _migrate_v1_to_v2(project_dir, manifest, original_bytes, stats)
            original_bytes = None

        capture_bucket: list[SyncedSkillsView] | None = getattr(_sync_view_capture, "bucket", None)
        reconciled_files: dict[str, tuple[Files, str]] = {}
        projected_files: dict[str, tuple[Files, str]] | None = {} if capture_bucket is not None else None
        known_nonempty_skills: set[str] = set()
        _reconcile_runtime_skills(project_dir, manifest, reset_skills, reconciled_files=reconciled_files)
        sources = catalog(profile_dir, mapping, global_skills_dir, project_dir, shared=shared_skills)
        _sync_skills(
            project_dir,
            manifest,
            sources.effective(),
            stats,
            reset_skills,
            reconciled_files=reconciled_files,
            projected_files=projected_files,
            known_nonempty=known_nonempty_skills,
        )
        dest_files = enumerate_dest_files(project_dir, exclude_skills=True)
        all_keys = {
            rel for rel in mapping.keys() | dest_files | manifest.entries.keys() if not rel.startswith(SKILL_PREFIX)
        }

        for rel in sorted(all_keys):
            p_exists = rel in mapping
            d_exists = rel in dest_files
            m = manifest.entries.get(rel)
            try:
                _ensure_dest_within(project_dir, rel)
                _apply_decision(
                    profile_dir,
                    project_dir,
                    rel,
                    mapping.get(rel, rel),
                    p_exists,
                    d_exists,
                    m,
                    manifest,
                    stats,
                    p_meta=file_digests.get(rel),
                )
            except ValueError as e:
                logger.warning("profile sync skip %s (escape guard): %s", rel, e)
                stats["errors"] += 1
            except OSError as e:
                logger.warning("profile sync skip %s: %s", rel, e)
                stats["errors"] += 1

        manifest.content_mode = content_mode
        _sync_claude_projection(
            project_dir,
            manifest,
            projection_adapter,
            known_nonempty_skills=known_nonempty_skills,
        )
        save_manifest(project_dir, manifest, original_bytes)
        if capture_bucket is not None and projected_files is not None:
            capture_bucket.append(
                SyncedSkillsView(
                    catalog=sources,
                    manifest_skills={name: dict(entry) for name, entry in manifest.skills.items()},
                    projected_files=projected_files,
                )
            )
        return stats


def get_profile_status(
    profile_dir: Path,
    project_dir: Path,
    content_mode: ContentMode,
) -> dict[str, object]:
    """Return project-local files that a full built-in reset would discard."""
    mapping = _require_profile_mapping(profile_dir, content_mode)

    loaded = load_manifest(project_dir)
    dest_files = enumerate_dest_files(project_dir)
    dest_symlinks = _enumerate_dest_symlinks(project_dir)
    if loaded is None:
        legacy_custom = _unmanaged_claude_files(project_dir, {})
        customized_files = sorted(dest_files | dest_symlinks | legacy_custom | mapping.keys())
        return {"customized": bool(customized_files), "customized_files": customized_files}

    manifest, _ = loaded
    customized = set(dest_symlinks) | _unmanaged_claude_files(project_dir, manifest.projections)
    for name, baseline in manifest.skills.items():
        path = checked_path(project_dir, ".agents", "skills", name)
        if not path.is_dir() or own_hash(read_folder(path)) != baseline["hash"]:
            customized.add(f"{SKILL_PREFIX}{name}/SKILL.md")
    for rel in dest_files:
        if rel.startswith(SKILL_PREFIX) and rel.split("/")[2] in manifest.skills:
            continue
        entry = manifest.entries.get(rel)
        if entry is None or entry.get("source") == "tombstone":
            customized.add(rel)
            continue
        try:
            dest = _ensure_dest_within(project_dir, rel)
            if sha256_file(dest) != entry.get("sha256"):
                customized.add(rel)
        except OSError, ValueError:
            customized.add(rel)

    for rel in mapping:
        if rel.startswith(SKILL_PREFIX) or rel in dest_files:
            continue
        customized.add(rel)

    files = sorted(customized)
    return {"customized": bool(files), "customized_files": files}


def force_resync_profile(
    profile_dir: Path,
    project_dir: Path,
    content_mode: ContentMode,
    *,
    paths: Iterable[str] | None = None,
    confirm_overwrite: bool = False,
    projection_adapter: SkillProjectionAdapter = DEFAULT_PROJECTION_ADAPTER,
) -> dict:
    """强制按 P 覆盖 D 并更新 manifest 与投影，清除 tombstone。"""
    mapping = _require_profile_mapping(profile_dir, content_mode)

    target = {_normalize_profile_rel_path(rel) for rel in paths} if paths is not None else set(mapping)

    project_dir.mkdir(parents=True, exist_ok=True)

    with _project_lock(project_dir):
        manifest, original_bytes = load_manifest(project_dir) or (Manifest.empty(), None)
        stats = _new_stats()
        _reconcile_runtime_skills(project_dir, manifest)
        reset = (
            set(manifest.skills)
            if paths is None
            else {rel.split("/")[2] for rel in target if rel.startswith(SKILL_PREFIX)}
        )
        if not confirm_overwrite:
            for name in reset & manifest.skills.keys():
                path = checked_path(project_dir, ".agents", "skills", name)
                if not path.is_dir() or own_hash(read_folder(path)) != manifest.skills[name]["hash"]:
                    raise ConflictError("skill_confirm_overwrite", name=name)
        sources = catalog(
            profile_dir, mapping, DataRootLayout.for_project_dir(project_dir).global_skills_dir, project_dir
        )
        _sync_skills(project_dir, manifest, sources.effective(), stats, reset)
        if paths is None:
            _trash_discarded_files(profile_dir, project_dir, mapping, manifest.projections)
            for top in (_PROFILE_TOP_FILE, _LEGACY_TOP_FILE, _LEGACY_TREE_ROOT):
                _remove_path_for_reset(project_dir / top)
            tree = project_dir / _PROFILE_TREE_ROOT
            if tree.is_dir():
                for child in tree.iterdir():
                    if child.name != _SKILLS_SUBDIR:
                        _remove_path_for_reset(child)
            manifest.entries.clear()
            manifest.projections.clear()
        for rel in sorted(target):
            if rel.startswith(SKILL_PREFIX):
                continue
            source_rel = mapping.get(rel)
            p = profile_dir / source_rel if source_rel else None
            if p is None or not p.is_file():
                logger.warning("force_resync skip missing profile file: %s", rel)
                continue
            try:
                _ensure_dest_within(project_dir, rel)
                d = project_dir / rel
                _safe_copy(p, d)
                sha = sha256_file(p)
                manifest.entries[rel] = _profile_active_entry(sha, p.stat().st_size)
                stats["created"] += 1
                stats["repaired"] += 1
            except ValueError as e:
                logger.warning("force_resync skip %s (escape guard): %s", rel, e)
                stats["errors"] += 1
            except OSError as e:
                logger.warning("force_resync skip %s: %s", rel, e)
                stats["errors"] += 1

        manifest.content_mode = content_mode
        _sync_claude_projection(project_dir, manifest, projection_adapter)
        save_manifest(project_dir, manifest, original_bytes)
        return stats
