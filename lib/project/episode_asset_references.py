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
from lib.project.asset_types import asset_name_comparison_key, resolve_asset_key
from lib.references.reference_catalog import ReferenceCatalog, build_reference_catalog, split_derivative_reference
from lib.script.script_references import payload_reference_names
from lib.script.script_skeleton import resolve_kind_items


def _resolve_bucket_key(bucket: object, name: str) -> str | None:
    key = resolve_asset_key(bucket, name)
    if key is not None or not isinstance(bucket, Mapping):
        return key
    target = asset_name_comparison_key(name)
    found: str | None = None
    for raw in bucket:
        if isinstance(raw, str) and asset_name_comparison_key(raw) == target:
            found = raw
    return found


@dataclass(frozen=True, slots=True)
class ReferencedAsset:
    """一条被本集引用的资产或衍生。"""

    asset_type: str
    name: str
    owner: str | None = None


def _resolve_references(
    project: Mapping[str, Any], catalog: ReferenceCatalog, names: Iterable[str]
) -> set[ReferencedAsset]:
    referenced: set[ReferencedAsset] = set()
    for name in names:
        entry = catalog.resolve(name)
        if entry is None:
            continue
        bucket = project.get(entry.spec.bucket_key)
        owner_key = _resolve_bucket_key(bucket, entry.asset_name)
        if owner_key is None:
            continue
        _base, derivative_name = split_derivative_reference(entry.name)
        referenced.add(ReferencedAsset(asset_type=entry.asset_type, name=owner_key))
        if not derivative_name:
            continue
        table = derivative_table(bucket.get(owner_key) if isinstance(bucket, Mapping) else None)
        derivative_key = _resolve_bucket_key(table, derivative_name)
        if derivative_key is None:
            continue
        referenced.add(
            ReferencedAsset(
                asset_type=entry.asset_type,
                name=derivative_artifact_id(owner_key, derivative_key),
                owner=owner_key,
            )
        )
    return referenced


def episode_asset_shot_ids(
    project: Mapping[str, Any], script: Mapping[str, Any] | None
) -> dict[ReferencedAsset, tuple[str, ...]]:
    """本集每个被引用资产出现在哪些镜头，按脚本顺序给出镜号；衍生引用同时记到本体上。"""

    if script is None:
        return {}
    items, id_field, kind = resolve_kind_items(dict(script))
    if not isinstance(items, list):
        return {}
    catalog = build_reference_catalog(project)
    shots: dict[ReferencedAsset, list[str]] = {}
    for item in items:
        if not isinstance(item, Mapping) or not isinstance(shot_id := item.get(id_field), str) or not shot_id:
            continue
        names = payload_reference_names({kind: [item]})
        for referenced in _resolve_references(project, catalog, names):
            ids = shots.setdefault(referenced, [])
            if shot_id not in ids:
                ids.append(shot_id)
    return {referenced: tuple(ids) for referenced, ids in shots.items()}


__all__ = ["ReferencedAsset", "episode_asset_shot_ids"]
