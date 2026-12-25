"""本集引用的资产：一集正式脚本里写到的资产与衍生，按资产表的落盘真名给出。

「本集要用到哪些资产图」只在这里算一次：集层批量生成资产图、Agent 按集列出与生成待生成资产、
制作状态里「本集引用的资产缺资产图」都取这一份，三处不各自拼集合。

引用落点与级联改名、引用状态共用 :func:`lib.script.script_references.payload_reference_names`
（引用数组、``speaker``、正文 ``@[名称]``），名字归属由 :class:`ReferenceCatalog` 决议，未登记的
名字不算。批量生成时，衍生引用 ``本体/衍生`` 同时算引用了本体：衍生资产图是对本体资产图的一次编辑，
本体没有可用资产图时衍生无从生成。工作流清单只列脚本直接引用的名称。
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from lib.project.asset_derivatives import derivative_artifact_id, derivative_table
from lib.project.asset_types import ASSET_SPECS, asset_name_comparison_key, normalize_asset_name
from lib.references.reference_catalog import (
    REFERENCE_ATTRIBUTION_ORDER,
    ReferenceCatalog,
    build_reference_catalog,
    split_derivative_reference,
)
from lib.script.script_references import payload_reference_names
from lib.script.script_skeleton import resolve_kind_items


@dataclass(frozen=True, slots=True)
class _BucketKeyIndex:
    """资产桶落盘真名的 O(1) 解析表，与 ``resolve_asset_key`` / ``_resolve_bucket_key`` 同口径（后写胜出）。"""

    by_nfc: dict[str, str]
    by_comparison: dict[str, str]

    @classmethod
    def from_bucket(cls, bucket: object) -> _BucketKeyIndex:
        if not isinstance(bucket, Mapping):
            return cls(by_nfc={}, by_comparison={})
        is_dict = isinstance(bucket, dict)
        by_nfc: dict[str, str] = {}
        by_comparison: dict[str, str] = {}
        for raw in bucket:
            if not isinstance(raw, str):
                continue
            if is_dict:
                by_nfc[normalize_asset_name(raw)] = raw
            by_comparison[asset_name_comparison_key(raw)] = raw
        return cls(by_nfc=by_nfc, by_comparison=by_comparison)

    def resolve(self, name: str) -> str | None:
        hit = self.by_nfc.get(normalize_asset_name(name))
        if hit is not None:
            return hit
        return self.by_comparison.get(asset_name_comparison_key(name))


@dataclass(frozen=True, slots=True)
class ReferencedAsset:
    """一条被本集引用的资产或衍生。"""

    asset_type: str
    name: str
    owner: str | None = None


class EpisodeAssetReferenceIndex:
    """项目级引用解析索引：预建 :class:`ReferenceCatalog` 与各桶归一化真名映射，跨多集复用。"""

    def __init__(self, project: Mapping[str, Any], catalog: ReferenceCatalog | None = None) -> None:
        self.catalog = catalog if catalog is not None else build_reference_catalog(project)
        bucket_indexes = {
            spec.bucket_key: _BucketKeyIndex.from_bucket(project.get(spec.bucket_key)) for spec in ASSET_SPECS.values()
        }
        derivative_indexes: dict[tuple[str, str], _BucketKeyIndex] = {}
        resolved_by_key: dict[str, tuple[ReferencedAsset, ...]] = {}

        for asset_type in REFERENCE_ATTRIBUTION_ORDER:
            for ref_key in self.catalog.reference_names(asset_type):
                if ref_key in resolved_by_key:
                    continue
                entry = self.catalog.lookup(asset_type, ref_key)
                if entry is None:
                    continue
                bucket_key = entry.spec.bucket_key
                owner_key = bucket_indexes[bucket_key].resolve(entry.asset_name)
                if owner_key is None:
                    continue
                owner_ref = ReferencedAsset(asset_type=entry.asset_type, name=owner_key)
                _base, derivative_name = split_derivative_reference(entry.name)
                if not derivative_name:
                    resolved_by_key[ref_key] = (owner_ref,)
                    continue
                deriv_cache_key = (bucket_key, owner_key)
                deriv_index = derivative_indexes.get(deriv_cache_key)
                if deriv_index is None:
                    bucket = project.get(bucket_key)
                    table = derivative_table(bucket.get(owner_key) if isinstance(bucket, Mapping) else None)
                    deriv_index = _BucketKeyIndex.from_bucket(table)
                    derivative_indexes[deriv_cache_key] = deriv_index
                derivative_key = deriv_index.resolve(derivative_name)
                if derivative_key is None:
                    resolved_by_key[ref_key] = (owner_ref,)
                    continue
                deriv_ref = ReferencedAsset(
                    asset_type=entry.asset_type,
                    name=derivative_artifact_id(owner_key, derivative_key),
                    owner=owner_key,
                )
                resolved_by_key[ref_key] = (owner_ref, deriv_ref)

        self._resolved_by_key = resolved_by_key

    def resolve_names(self, names: Iterable[str]) -> set[ReferencedAsset]:
        resolved_by_key = self._resolved_by_key
        referenced: set[ReferencedAsset] = set()
        for name in names:
            refs = resolved_by_key.get(name)
            if refs is None:
                refs = resolved_by_key.get(asset_name_comparison_key(name))
            if refs is not None:
                referenced.update(refs)
        return referenced


def build_episode_asset_reference_index(project: Mapping[str, Any]) -> EpisodeAssetReferenceIndex:
    """为同一项目构建一次引用解析索引，供多集聚合重复复用。"""
    return EpisodeAssetReferenceIndex(project)


def episode_asset_shot_ids(
    project: Mapping[str, Any],
    script: Mapping[str, Any] | None,
    *,
    reference_index: EpisodeAssetReferenceIndex | None = None,
    ref_names_out: set[str] | None = None,
) -> dict[ReferencedAsset, tuple[str, ...]]:
    """本集每个被引用资产出现在哪些镜头，按脚本顺序给出镜号；衍生引用同时记到本体上。

    传入 ``reference_index`` 可跨多集复用预建的引用目录与桶真名索引；传入 ``ref_names_out``
    会在同一遍扫描里收集整份剧本的全部引用名（与 :func:`payload_reference_names` 同口径），
    避免对同一份剧本扫描两遍。
    """
    if script is None:
        return {}
    items, id_field, kind = resolve_kind_items(dict(script))
    if not isinstance(items, list):
        if ref_names_out is not None:
            ref_names_out.update(payload_reference_names(script))
        return {}
    if ref_names_out is not None:
        for key, value in script.items():
            if key != kind and isinstance(value, (dict, list, str)):
                ref_names_out.update(payload_reference_names({key: value}))
    index = reference_index if reference_index is not None else EpisodeAssetReferenceIndex(project)
    shots: dict[ReferencedAsset, list[str]] = {}
    shots_seen: dict[ReferencedAsset, set[str]] = {}
    for item in items:
        names = payload_reference_names({kind: [item]})
        if ref_names_out is not None:
            ref_names_out.update(names)
        if not isinstance(item, Mapping) or not isinstance(shot_id := item.get(id_field), str) or not shot_id:
            continue
        for referenced in index.resolve_names(names):
            seen = shots_seen.get(referenced)
            if seen is None:
                shots_seen[referenced] = {shot_id}
                shots[referenced] = [shot_id]
            elif shot_id not in seen:
                seen.add(shot_id)
                shots[referenced].append(shot_id)
    return {referenced: tuple(ids) for referenced, ids in shots.items()}


__all__ = [
    "EpisodeAssetReferenceIndex",
    "ReferencedAsset",
    "build_episode_asset_reference_index",
    "episode_asset_shot_ids",
]
