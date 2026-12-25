"""模型名对应条目（见 ADR 0013）：由模型名在一组条目里找出对应的那一条。

规则只有名字这一层，不存储对应关系，也不修改条目：调用方每次拿当前目录的条目现查。名字归一化沿用
``arcreel_catalog_core.normalize_model_name``，构建侧的名字冲突检查与这里是同一份实现。
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from arcreel_catalog_core import CatalogEntry, EntryKey, normalize_model_name

_EXACT_NAME, _EXACT_ALIAS, _NORMALIZED_NAME, _NORMALIZED_ALIAS = range(4)

type _RankBuckets = tuple[
    Mapping[str, CatalogEntry | None],
    Mapping[str, CatalogEntry | None],
    Mapping[str, CatalogEntry | None],
    Mapping[str, CatalogEntry | None],
]


def _record_all_media(bucket: dict[str, CatalogEntry | None], key: str, entry: CatalogEntry) -> None:
    """记录不限媒体类型时的命中：同媒体类型保留目录顺序第一个，跨媒体类型标记为 ``None``（两栖歧义）。"""
    if key not in bucket:
        bucket[key] = entry
        return
    existing = bucket[key]
    if existing is not None and existing.media_type != entry.media_type:
        bucket[key] = None


@dataclass(frozen=True, slots=True)
class EntryMatchIndex:
    """不可变的 O(1) 条目索引，与 :func:`match_entry` 语义完全一致，同时供 :func:`get_entry` 按键直查。"""

    _by_key: Mapping[EntryKey, CatalogEntry]
    _by_media: Mapping[str | None, _RankBuckets]

    @classmethod
    def from_entries(cls, entries: Iterable[CatalogEntry]) -> EntryMatchIndex:
        by_key: dict[EntryKey, CatalogEntry] = {}
        all_buckets: tuple[
            dict[str, CatalogEntry | None],
            dict[str, CatalogEntry | None],
            dict[str, CatalogEntry | None],
            dict[str, CatalogEntry | None],
        ] = ({}, {}, {}, {})
        media_buckets: dict[
            str,
            tuple[
                dict[str, CatalogEntry | None],
                dict[str, CatalogEntry | None],
                dict[str, CatalogEntry | None],
                dict[str, CatalogEntry | None],
            ],
        ] = {}

        for entry in entries:
            by_key.setdefault(entry.key, entry)
            mb = media_buckets.get(entry.media_type)
            if mb is None:
                mb = ({}, {}, {}, {})
                media_buckets[entry.media_type] = mb

            norm_name = normalize_model_name(entry.name)
            _record_all_media(all_buckets[0], entry.name, entry)
            _record_all_media(all_buckets[2], norm_name, entry)
            mb[0].setdefault(entry.name, entry)
            mb[2].setdefault(norm_name, entry)

            for alias in entry.aliases:
                norm_alias = normalize_model_name(alias)
                _record_all_media(all_buckets[1], alias, entry)
                _record_all_media(all_buckets[3], norm_alias, entry)
                mb[1].setdefault(alias, entry)
                mb[3].setdefault(norm_alias, entry)

        by_media: dict[str | None, _RankBuckets] = {None: all_buckets, **media_buckets}
        return cls(_by_key=by_key, _by_media=by_media)

    def get(self, key: EntryKey) -> CatalogEntry | None:
        return self._by_key.get(key)

    def match(
        self,
        model_name: str,
        *,
        media_type: str | None = None,
        binding: EntryKey | None = None,
    ) -> CatalogEntry | None:
        if binding is not None:
            bound = self._by_key.get(binding)
            if bound is not None and media_type in (None, bound.media_type):
                return bound
        buckets = self._by_media.get(media_type)
        if buckets is None:
            return None
        exact_name, exact_alias, norm_name, norm_alias = buckets
        if model_name in exact_name:
            return exact_name[model_name]
        if model_name in exact_alias:
            return exact_alias[model_name]
        normalized = normalize_model_name(model_name)
        if normalized in norm_name:
            return norm_name[normalized]
        if normalized in norm_alias:
            return norm_alias[normalized]
        return None


def _hit_rank(model_name: str, normalized: str, entry: CatalogEntry) -> int | None:
    """条目对这个模型名的最好一档命中；对不上返回 ``None``。"""
    if model_name == entry.name:
        return _EXACT_NAME
    if model_name in entry.aliases:
        return _EXACT_ALIAS
    if normalized == normalize_model_name(entry.name):
        return _NORMALIZED_NAME
    if any(normalized == normalize_model_name(alias) for alias in entry.aliases):
        return _NORMALIZED_ALIAS
    return None


def match_entry(
    entries: Iterable[CatalogEntry],
    model_name: str,
    *,
    media_type: str | None = None,
    binding: EntryKey | None = None,
) -> CatalogEntry | None:
    """模型名对应的条目；对应不上，或不能唯一确定时返回 ``None``。

    ``binding`` 是用户为这个模型指定的条目：它在 ``entries`` 里（且与 ``media_type`` 一致）就直接取它；
    条目已不在目录里，或与媒体类型不符时，绑定不生效，继续按名字查。

    按名字查时，只看与 ``media_type`` 一致的条目（不给则不限），取命中最靠前的一档：精确的官方模型名、
    精确的模型别名、归一化的官方模型名、归一化的模型别名。一个名字同时命中同一媒体类型下的多个条目时按
    目录顺序取第一个；命中的是不同媒体类型的条目（两栖模型）而没有给 ``media_type`` 时无法选择，返回
    ``None``，由调用方先确定媒体类型。已下线的条目照常对应。
    """
    candidates = [entry for entry in entries if media_type in (None, entry.media_type)]
    if binding is not None:
        bound = next((entry for entry in candidates if entry.key == binding), None)
        if bound is not None:
            return bound
    normalized = normalize_model_name(model_name)
    hits = [(rank, entry) for entry in candidates if (rank := _hit_rank(model_name, normalized, entry)) is not None]
    if not hits:
        return None
    best = min(rank for rank, _ in hits)
    top = [entry for rank, entry in hits if rank == best]
    if len({entry.media_type for entry in top}) > 1:
        return None
    return top[0]
