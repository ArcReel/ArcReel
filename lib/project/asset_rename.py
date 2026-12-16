"""资产级联重命名的纯函数层：剧本/草稿引用改写、关联文件迁移规划与结果报告。

资产以 name 为身份（见 docs/adr/0057），重命名是一次级联事务：资产桶 key、全部剧集剧本
与 script_plan 草稿里的名称引用（引用数组 / speaker / ``@[名称]`` mention）、按名命名的关联文件
（不变式「文件 stem = 资产名」）须一次改齐。本模块承载其中**无副作用**的部分——引用改写
（就地改 dict、返回改写数）与文件迁移规划（返回 (src, dst) 列表）——供 ProjectManager 的
编排入口在锁内先扫描（dry-run 预览与执行共用同一套扫描）再落盘。删除资产前的引用预览
（:class:`AssetDeletionPreview`）复用同一套扫描。

名字引用判等一律走比对坐标系（strip + NFC，见
:func:`lib.project.asset_types.asset_name_comparison_key`）：正文与引用数组可能带两端空白或以 NFD
形式存量落盘，按字节比对会漏改同一资产的引用。文件 stem 仍只做 NFC，避免改变路径语义。
"""

import posixpath
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from lib.director.lifecycle import rewrite_bindings
from lib.material.project_media import list_unversioned_media_locators
from lib.material.storage import MediaLocator, normalize_project_media_path
from lib.project.asset_types import (
    ASSET_SPECS,
    AssetSpec,
    asset_name_comparison_key,
    normalize_asset_name,
    rekey_equivalent_entries,
)
from lib.references.reference_catalog import renamed_reference, split_derivative_reference
from lib.script.grid.models import ReferenceImage
from lib.script.reference_video.text_parser import rewrite_mentions
from lib.script.script_references import iter_reference_sites


class AssetRenameNotFoundError(KeyError):
    """旧名在资产桶中不存在。message 含恢复导向提示（可能上次重命名已成功）。"""


class AssetRenameConflictError(ValueError):
    """目标名与既有同类型资产归一化判定冲突，整体拒绝、不落盘。"""

    def __init__(self, conflict_name: str):
        super().__init__(f"目标名与既有资产 {conflict_name!r} 冲突（按 NFC 归一判定），请换一个名字或先处理既有资产")
        self.conflict_name = conflict_name


class AssetRenameFileCollisionError(ValueError):
    """迁移目标文件已被占用，整体拒绝、不落盘。

    占用者是无对应资产的孤儿文件（有资产时先被 :class:`AssetRenameConflictError` 拦下），
    落盘处的 ``os.replace`` 会静默销毁它。
    """

    def __init__(self, destination: Path):
        super().__init__(f"迁移目标文件已存在: {destination}，请先移除该文件或换一个名字")
        self.destination = destination


class AssetRenameHistoryCollisionError(ValueError):
    """新名下已有保留的版本历史，整体拒绝、不落盘。

    早先的资产删除只删资产桶 key，版本记录与快照留在项目里：迁移过去会覆盖这份
    历史且不可恢复。与孤儿文件同口径——宁可 fail loud 让用户先处理，也不静默销毁。
    """

    def __init__(self, resource_id: str):
        super().__init__(f"新名 {resource_id!r} 下已有保留的版本历史，请先清理该历史或换一个名字")
        self.resource_id = resource_id


@dataclass(frozen=True)
class AssetRenameReport:
    """级联重命名的影响报告。dry-run 预览与实际执行共用同一次扫描，数字必然一致。"""

    table: str
    old_name: str
    new_name: str
    episodes: int
    references: int
    files: int
    dry_run: bool


@dataclass(frozen=True)
class AssetEpisodeReferences:
    """一集里指向某资产的引用处数。"""

    episode: int
    references: int


@dataclass(frozen=True)
class AssetDeletionPreview:
    """删除资产前的引用预览：与重命名同一套扫描，删除后这些引用会悬空。

    ``references`` 是全部引用处数，与同一资产的重命名预览一致；``episodes`` 按集号升序列出
    其中能归到某一集的部分。
    """

    table: str
    name: str
    references: int
    episodes: tuple[AssetEpisodeReferences, ...]


_LIST_FIELDS_BY_TYPE: dict[str, frozenset[str]] = {
    asset_type: frozenset(spec.reference_list_fields) for asset_type, spec in ASSET_SPECS.items()
}


def rewrite_payload_references(payload: dict, asset_type: str, old_name: str, new_name: str) -> int:
    """就地把剧本/草稿 payload 中指向 *old_name* 的名称引用改写为 *new_name*，返回改写数。

    落点集合由 :func:`lib.script.script_references.iter_reference_sites` 定义（引用数组、
    ``speaker`` 字段、单元正文与分镜画面描述里的 ``@[名称]`` 记号）；``character`` 另有旧式剧本内嵌的顶层
    ``characters`` 镜像 dict 要 re-key + 同步路径字段。

    *old_name* 可以是 ``角色/衍生`` 形态（衍生改名）：命中判定由
    :func:`lib.references.reference_catalog.renamed_reference` 统一给出——本体改名连带改写其下全部
    衍生引用，衍生改名只动该角色的那一套。``speaker`` 只承载本体名，故衍生改名扫到它时
    自然不命中。

    只识别骨架结构、不校验语义：结构校验由写盘统一入口的「不更坏」守卫兜底。
    """
    list_fields = _LIST_FIELDS_BY_TYPE[asset_type]
    count = rewrite_bindings(payload, asset_type, lambda name: renamed_reference(name, old_name, new_name))

    if asset_type == "character" and not split_derivative_reference(asset_name_comparison_key(old_name))[1]:
        embedded = payload.get("characters")
        if isinstance(embedded, dict):
            keys_before = list(embedded)
            entry = rekey_equivalent_entries(embedded, old_name, new_name)
            if entry is not None:
                if list(embedded) != keys_before:
                    count += 1
                if isinstance(entry, dict):
                    count += rewrite_entry_paths(entry, ASSET_SPECS[asset_type], old_name, new_name)

    for kind, value, write in iter_reference_sites(payload, list_fields, with_speaker=asset_type == "character"):
        if kind in ("text", "scene"):
            rewritten, changes = rewrite_mentions(value, old_name, new_name)
            if changes:
                write(rewritten)
                count += changes
            continue
        renamed = renamed_reference(value, old_name, new_name)
        if renamed is not None and renamed != value:
            write(renamed)
            count += 1
    return count


def rewrite_grid_reference_images(
    references: list[ReferenceImage],
    asset_type: str,
    old_name: str,
    new_name: str,
    path_rewrites: Mapping[str, str],
) -> int:
    """就地把宫格记录冻结的参考图里指向 *old_name* 的条目改写为 *new_name*，返回改写数。

    宫格记录冻结的是生成那一刻实际发出的参考图（路径、名字、类型），宫格与切格分镜的依据
    按它重放；改名搬走了资产图却不改记录，重放就读不到图，宫格因此误判过期。名字按
    :func:`renamed_reference` 判定（本体改名连带衍生），路径只在命中 *path_rewrites*
    （本次改名实际迁移的文件，键与值都是项目相对路径）时改写——不是按名命名的文件不会被搬走，
    原路径仍然有效。
    """
    count = 0
    for reference in references:
        if reference.ref_type != asset_type:
            continue
        renamed = renamed_reference(reference.name, old_name, new_name)
        if renamed is None:
            continue
        path = path_rewrites.get(unicodedata.normalize("NFC", reference.path), reference.path)
        if renamed != reference.name or path != reference.path:
            reference.name = renamed
            reference.path = path
            count += 1
    return count


def product_ref_sequence(stem: str, name: str) -> str | None:
    """返回按商品名命名的原图序号（保留前导零）。"""
    base, separator, suffix = normalize_asset_name(stem).rpartition("_")
    if separator and base == normalize_asset_name(name) and suffix.isascii() and suffix.isdigit():
        return suffix
    return None


def renamed_file_stem(stem: str, old_name: str, new_name: str, *, allow_sequence: bool = False) -> str | None:
    """按「文件 stem = 资产名」不变式推导改名后的 stem；与旧名无关时返回 None。

    默认只认 stem 归一后**精确等于**旧名（sheet / 参考图 / 参考音频）。``allow_sequence``
    表示该位置的文件全部按 ``名_{序号}`` 机械命名（product 多图序列，见
    server/routers/projects/files.py 的 sequenced 命名），此时**只**认 ``旧名_{序号}``，不再认 stem
    恰好等于旧名的文件：资产名本身允许下划线加数字（``validate_asset_name`` 不禁），
    商品 ``Cup_1`` 与 ``Cup`` 并存时，``Cup`` 的第 1 张原图 ``Cup_1.png`` 的 stem 恰好等于
    ``Cup_1``，按精确同名认会把它当成 ``Cup_1`` 自己的文件。普通目录不要开 ``allow_sequence``，
    否则兄弟资产「旧名_2」的文件会被一并卷走、路径字段改成悬空。

    比对与拼接都在归一坐标系上进行——macOS 落盘的文件名可能是 NFD。
    """
    if not allow_sequence:
        return new_name if normalize_asset_name(stem) == normalize_asset_name(old_name) else None
    sequence = product_ref_sequence(stem, old_name)
    return f"{new_name}_{sequence}" if sequence is not None else None


def renamed_relpath(rel: str, old_name: str, new_name: str, *, allow_sequence: bool = False) -> str | None:
    """把路径字段值中的文件 stem 从旧名改为新名；stem 与旧名无关时返回 None。"""
    path = PurePosixPath(rel.replace("\\", "/"))
    new_stem = renamed_file_stem(path.stem, old_name, new_name, allow_sequence=allow_sequence)
    if new_stem is None:
        return None
    return str(path.with_name(new_stem + path.suffix))


def rewrite_entry_paths(entry: dict, spec: AssetSpec, old_name: str, new_name: str) -> int:
    """就地同步资产 entry 内按名命名的路径字段（sheet / 参考图 / 参考音频 / 多图序列），返回改写数。

    改写范围与 :func:`plan_asset_file_renames` 的迁移范围逐维对齐，两侧用同一个谓词：只动
    落在该资产类型目录本级及其 ``refs`` / ``refs_audio`` 子目录下、且 stem 命中旧名的值；
    ``旧名_{序号}`` 形态只在多图序列资产的 ``refs`` 子目录放行，其余位置一律精确同名。
    用户手动指到别处的路径（如 ``thumbnails/旧名.png``）不动——那里的文件不在迁移范围内，
    改了字段就会把一条原本有效的引用指成空。
    """
    layout = dict(_named_file_layout(spec))

    def rewrite(value: str) -> str | None:
        parent = PurePosixPath(value.replace("\\", "/")).parent
        allow_sequence = layout.get(parent)
        if allow_sequence is None:
            return None
        renamed = renamed_relpath(value, old_name, new_name, allow_sequence=allow_sequence)
        return renamed if renamed != value else None

    count = 0
    for field in (spec.sheet_field, "reference_image", "reference_audio"):
        value = entry.get(field)
        if isinstance(value, str) and value:
            renamed = rewrite(value)
            if renamed is not None:
                entry[field] = renamed
                count += 1
    images = entry.get("reference_images")
    if isinstance(images, list):
        for i, value in enumerate(images):
            if isinstance(value, str) and value:
                renamed = rewrite(value)
                if renamed is not None:
                    images[i] = renamed
                    count += 1
    return count


def _named_file_layout(spec: AssetSpec) -> tuple[tuple[PurePosixPath, bool], ...]:
    """按名命名的资产文件所在的目录（项目相对），及该目录是否放行 ``名字_{序号}`` 形态。"""
    base = PurePosixPath(spec.subdir)
    sequenced_refs = "reference_images" in spec.extra_list_fields
    return ((base, False), (base / "refs", sequenced_refs), (base / "refs_audio", False))


def _named_file_dirs(project_dir: Path, spec: AssetSpec) -> list[tuple[Path, bool]]:
    candidates = ((project_dir.joinpath(*directory.parts), allow) for directory, allow in _named_file_layout(spec))
    return [(directory, allow_sequence) for directory, allow_sequence in candidates if directory.is_dir()]


REFERENCE_FILE_FIELDS = ("reference_image", "reference_audio", "reference_images")


def named_file_fields(spec: AssetSpec) -> tuple[str, ...]:
    """该类型条目里按名归属的文件字段：资产图字段，与该类型登记的参考文件字段。"""
    return (
        spec.sheet_field,
        *(
            field
            for field in REFERENCE_FILE_FIELDS
            if field in spec.extra_string_fields or field in spec.extra_list_fields
        ),
    )


def owns_named_file(spec: AssetSpec, name: str, rel: str) -> bool:
    """项目相对路径 *rel* 是 *name* 名下的文件，与 :func:`asset_files_named` 同一判据。

    资产图、参考图与参考音频按名归属、不跨资产共用：改名只迁移、删除只带走、恢复只加回本资产名下的文件，
    指向别处的字段在这些操作之后可能悬空，所以写入时只接受本资产名下的路径。
    """
    path = PurePosixPath(rel.replace("\\", "/"))
    for directory, allow_sequence in _named_file_layout(spec):
        if path.parent == directory:
            return renamed_file_stem(path.stem, name, name, allow_sequence=allow_sequence) is not None
    return False


def owns_original_image_file(spec: AssetSpec, name: str, rel: str) -> bool:
    """项目相对路径 *rel* 是 *name* 名下 ``refs/`` 目录内的无版本原图文件（不含正式资产图）。"""
    if not spec.original_image_fields:
        return False
    path = PurePosixPath(rel.replace("\\", "/"))
    refs_dir = PurePosixPath(spec.subdir) / "refs"
    for directory, allow_sequence in _named_file_layout(spec):
        if directory == refs_dir and path.parent == directory:
            return renamed_file_stem(path.stem, name, name, allow_sequence=allow_sequence) is not None
    return False


def _owned_original_paths(
    spec: AssetSpec, name: str, entry: Mapping[str, object], fields: tuple[str, ...], *, retained: bool = False
) -> set[str]:
    paths: set[str] = set()
    for field in fields:
        value = entry.get(field)
        for item in value if isinstance(value, list) else (value,):
            if isinstance(item, str) and item:
                path = PurePosixPath(item.replace("\\", "/")).as_posix()
                if retained:
                    path = posixpath.normpath(path)
                try:
                    path = normalize_project_media_path(path)
                except ValueError:
                    continue
                if owns_original_image_file(spec, name, path):
                    paths.add(path)
    return paths


def _stored_path_spelling(project_dir: Path, requested: str, known: set[str]) -> str:
    if requested in known:
        return requested
    normalized = unicodedata.normalize("NFC", requested)
    folded = normalized.casefold()
    candidates = [rel for rel in known if unicodedata.normalize("NFC", rel).casefold() == folded]
    if not candidates:
        return requested
    target = project_dir / requested
    if target.is_symlink():
        return requested
    if target.exists():
        matches = [rel for rel in candidates if (project_dir / rel).exists() and target.samefile(project_dir / rel)]
        return matches[0] if len(matches) == 1 else requested
    canonical = [rel for rel in candidates if unicodedata.normalize("NFC", rel) == normalized]
    if len(canonical) == 1:
        return canonical[0]
    if len(candidates) != 1:
        return requested
    stored = candidates[0]
    actual = project_dir / stored
    parent = actual.parent
    alternate = parent.with_name(parent.name.swapcase())
    if not actual.exists() and alternate.is_dir() and alternate.samefile(parent):
        return stored
    return requested


def removed_owned_original_images(
    project_dir: Path,
    spec: AssetSpec,
    name: str,
    before_entry: Mapping[str, object],
    after_entry: Mapping[str, object],
) -> list[str]:
    """只清理已无原图或资产图字段引用的所属原图。"""
    fields = (*spec.original_image_fields, spec.sheet_field)
    before = _owned_original_paths(spec, name, before_entry, fields)
    surviving = _owned_original_paths(spec, name, after_entry, fields, retained=True)
    if before <= surviving:
        return []
    locators = {locator.path for locator in asset_media_locators_named(project_dir, spec, name)}
    originals = {_stored_path_spelling(project_dir, path, locators) for path in before}
    known = locators | originals
    retained = {_stored_path_spelling(project_dir, path, known) for path in surviving}
    return sorted(originals - retained)


def asset_files_named(project_dir: Path, spec: AssetSpec, name: str) -> list[Path]:
    """该资产类型落盘目录里以 *name* 命名的文件（资产图、原图、参考音频），与改名迁移同一范围。"""
    return [
        file
        for directory, allow_sequence in _named_file_dirs(project_dir, spec)
        for file in sorted(directory.iterdir())
        if file.is_file() and renamed_file_stem(file.stem, name, name, allow_sequence=allow_sequence) is not None
    ]


def asset_media_locators_named(project_dir: Path, spec: AssetSpec, name: str) -> list[MediaLocator]:
    """该项目媒体定位表中以 *name* 命名的无版本媒体定位，与 :func:`asset_files_named` 同一归属范围。"""
    return [
        locator
        for locator in list_unversioned_media_locators(project_dir, prefix=f"{spec.subdir}/")
        if owns_named_file(spec, name, locator.path)
    ]


def bind_original_image_paths(project_dir: Path, spec: AssetSpec, name: str, entry: dict) -> None:
    """保存原图引用时采用定位表的实际拼写，同时保留文件系统上独立存在的同名异形文件。"""
    fields = (*spec.original_image_fields, spec.sheet_field)
    paths = _owned_original_paths(spec, name, entry, fields)
    if not paths:
        return
    known = {locator.path for locator in asset_media_locators_named(project_dir, spec, name)}
    spellings = {path: _stored_path_spelling(project_dir, path, known) for path in paths}
    for field in fields:
        value = entry.get(field)
        if isinstance(value, list):
            entry[field] = [spellings.get(path, path) if isinstance(path, str) else path for path in value]
        elif isinstance(value, str):
            entry[field] = spellings.get(value, value)


def _rename_target_occupied(project_dir: Path, destination: Path, occupied: set[str]) -> bool:
    relative = destination.relative_to(project_dir).as_posix()
    if relative in occupied:
        return True
    folded = unicodedata.normalize("NFC", destination.name).casefold()
    aliases = [
        path.name
        for rel in occupied
        if (path := project_dir / rel).parent == destination.parent
        and unicodedata.normalize("NFC", path.name).casefold() == folded
    ]
    if not aliases:
        return False
    parent = next(path for path in destination.parents if path.is_dir())
    with tempfile.TemporaryDirectory(dir=parent, prefix=".rename-") as directory:
        probe = Path(directory)
        (probe / destination.name).touch()
        return any((probe / name).exists() for name in aliases)


def plan_asset_file_renames(
    project_dir: Path, spec: AssetSpec, old_name: str, new_name: str
) -> list[tuple[Path, Path]]:
    """扫描该资产类型的落盘目录与项目媒体定位表，规划 stem 命中旧名的文件迁移，返回 ``(src, dst)`` 列表。

    覆盖资产图目录本级与其上传子目录（``refs`` / ``refs_audio``），版本快照另由
    VersionManager 迁移。同时核对磁盘文件与 ``media_locator``，保证缓存已清理的远端原图
    在重命名时一并迁移，且目标路径被远端独存定位占用时同样拒绝碰撞。

    Raises:
        AssetRenameFileCollisionError: 某个迁移目标路径已被他人占用或被同批另一次迁移占用。
    """
    moves: list[tuple[Path, Path]] = []
    planned: set[str] = set()
    layout = dict(_named_file_layout(spec))
    locators = list_unversioned_media_locators(project_dir, prefix=f"{spec.subdir}/")
    occupied = {locator.path for locator in locators}
    owned = {rel for rel in occupied if owns_named_file(spec, old_name, rel)}
    sources = owned.copy()
    for file in asset_files_named(project_dir, spec, old_name):
        rel = file.relative_to(project_dir).as_posix()
        sources.add(_stored_path_spelling(project_dir, rel, owned))

    for rel in sorted(sources):
        src = project_dir / rel
        allow_sequence = layout[PurePosixPath(rel).parent]
        new_stem = renamed_file_stem(src.stem, old_name, new_name, allow_sequence=allow_sequence)
        if new_stem is None or src.stem == new_stem:
            continue
        destination = src.with_name(new_stem + src.suffix)
        dst_rel = destination.relative_to(project_dir).as_posix()
        if _rename_target_occupied(project_dir, destination, (occupied - {rel}) | planned):
            raise AssetRenameFileCollisionError(destination)
        if destination.exists() and not (src.exists() and destination.samefile(src)):
            raise AssetRenameFileCollisionError(destination)
        planned.add(dst_rel)
        moves.append((src, destination))

    return moves


def foreign_named_file_field(
    spec: AssetSpec, name: str, entry: Mapping[str, object], values: Mapping[str, object]
) -> str | None:
    """*values* 新写进按名归属的文件字段的路径里有不在 *name* 名下的，返回第一个这样的字段；都在则为 ``None``。

    只看新写入的值：条目里已有的值原样提交不算新写入。
    """
    for field in named_file_fields(spec):
        value, current = values.get(field), entry.get(field)
        written = value if isinstance(value, list) else [value]
        kept = current if isinstance(current, list) else [current]
        for item in written:
            if not isinstance(item, str) or not item or item in kept:
                continue
            try:
                path = normalize_project_media_path(item)
            except ValueError:
                return field
            if not owns_named_file(spec, name, path):
                return field
    return None


__all__ = [
    "REFERENCE_FILE_FIELDS",
    "AssetRenameConflictError",
    "AssetRenameFileCollisionError",
    "AssetRenameHistoryCollisionError",
    "AssetRenameNotFoundError",
    "AssetRenameReport",
    "asset_files_named",
    "asset_media_locators_named",
    "bind_original_image_paths",
    "foreign_named_file_field",
    "named_file_fields",
    "owns_named_file",
    "owns_original_image_file",
    "plan_asset_file_renames",
    "product_ref_sequence",
    "removed_owned_original_images",
    "renamed_file_stem",
    "renamed_relpath",
    "rewrite_entry_paths",
    "rewrite_grid_reference_images",
    "rewrite_payload_references",
]
