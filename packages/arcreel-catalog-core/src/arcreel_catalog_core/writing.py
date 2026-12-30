"""把读入后的条目写回目录数据的 JSON 形状，与 ``parse_entry`` 互逆。

用户修改存下的条目副本用它落库：副本与目录数据同一格式，读回时过同一个实例侧校验。
"""

from dataclasses import asdict
from typing import assert_never

from .model import (
    AudioFacts,
    CatalogEntry,
    DecisionFacts,
    ImageFacts,
    Meter,
    ModelFacts,
    PriceTable,
    TextFacts,
    VideoFacts,
)


def _put_recorded(raw: dict[str, object], optional: dict[str, object]) -> None:
    """写入已收录的可选模型事实；``None`` 表示未收录，不写出。显式 ``0`` 与 ``false`` 照常写出。"""
    raw.update({key: value for key, value in optional.items() if value is not None})


def _facts(facts: ModelFacts) -> dict[str, object]:
    match facts:
        case TextFacts():
            raw: dict[str, object] = {"image_input": facts.image_input, "structured_output": facts.structured_output}
            if facts.audio_input:
                raw["audio_input"] = True
            if facts.video_input:
                raw["video_input"] = True
            if facts.max_output_tokens is not None:
                raw["max_output_tokens"] = facts.max_output_tokens
            if facts.reasoning_efforts is not None:
                raw["reasoning_efforts"] = list(facts.reasoning_efforts)
            return raw
        case ImageFacts():
            raw = {
                "text_to_image": facts.text_to_image,
                "image_to_image": facts.image_to_image,
                "resolutions": list(facts.resolutions),
            }
            _put_recorded(
                raw,
                {
                    "max_reference_images": facts.max_reference_images,
                    "output_token_bases": dict(facts.output_token_bases) or None,
                    "output_token_scaled_bases": {
                        quality: {"base": rule.base, "multiplier": rule.multiplier}
                        for quality, rule in facts.output_token_scaled_bases.items()
                    }
                    or None,
                    "qualities": list(facts.qualities) or None,
                },
            )
            return raw
        case VideoFacts():
            constraints = facts.duration_constraints
            raw = {
                "durations": list(facts.durations),
                "resolutions": list(facts.resolutions),
                "duration_constraints": {
                    "by_resolution": {res: list(allowed) for res, allowed in constraints.by_resolution.items()},
                    "with_reference_images": list(constraints.with_reference_images),
                    **({"with_end_frame": list(constraints.with_end_frame)} if constraints.with_end_frame else {}),
                },
            }
            _put_recorded(
                raw,
                {
                    "max_reference_images": facts.max_reference_images,
                    "text_to_video": facts.text_to_video,
                    "first_frame": facts.first_frame,
                    "last_frame": facts.last_frame,
                    "reference_audio": facts.reference_audio,
                    "max_reference_audio_count": facts.max_reference_audio_count,
                    "max_reference_audio_total_seconds": facts.max_reference_audio_total_seconds,
                    "draft": (
                        {
                            "resolutions": list(facts.draft.resolutions),
                            "upgrade_resolutions": list(facts.draft.upgrade_resolutions),
                            **({"ttl_hours": facts.draft.ttl_hours} if facts.draft.ttl_hours is not None else {}),
                        }
                        if facts.draft is not None
                        else None
                    ),
                },
            )
            return raw
        case DecisionFacts():
            return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(facts).items() if v is not None}
        case AudioFacts():
            return {}
        case _:
            assert_never(facts)


def _meter(meter: Meter) -> dict[str, object]:
    raw: dict[str, object] = {
        "meter": meter.meter,
        "dims": list(meter.dims),
        "rows": [{"when": dict(row.when), "price": row.price} for row in meter.rows],
    }
    if meter.defaults:
        raw["defaults"] = dict(meter.defaults)
    if meter.free_allowance is not None:
        raw["free_allowance"] = meter.free_allowance
    if meter.cjk_double:
        raw["cjk_double"] = True
    return raw


def _price(price: PriceTable) -> dict[str, object]:
    return {"currency": price.currency, "meters": [_meter(meter) for meter in price.meters]}


def dump_entry(entry: CatalogEntry) -> dict[str, object]:
    """条目的 JSON 形状（可直接 ``json.dumps``）。缺省值的可选字段省略。"""
    raw: dict[str, object] = {
        "maker": entry.maker,
        "name": entry.name,
        "media_type": entry.media_type,
        "display_name": entry.display_name,
    }
    if entry.aliases:
        raw["aliases"] = list(entry.aliases)
    if entry.discontinued:
        raw["discontinued"] = True
    if entry.context_length is not None:
        raw["context_length"] = entry.context_length
    if entry.release_date is not None:
        raw["release_date"] = entry.release_date.isoformat()
    if entry.shutdown_date is not None:
        raw["shutdown_date"] = entry.shutdown_date.isoformat()
    if entry.successor is not None:
        raw["successor"] = entry.successor
    raw["facts"] = _facts(entry.facts)
    if entry.price is not None:
        raw["price"] = _price(entry.price)
    return raw
