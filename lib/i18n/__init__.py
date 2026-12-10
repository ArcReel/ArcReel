import logging
from collections.abc import Callable, Mapping
from typing import Any

from lib.project.asset_types import ASSET_TYPES, localize_asset_type

from .display_names import DisplayNames
from .en import assets as en_assets
from .en import emails as en_emails
from .en import errors as en_errors
from .en import events as en_events
from .en import providers as en_providers
from .en import system as en_system
from .en import templates as en_templates
from .en import validation as en_validation
from .ru import assets as ru_assets
from .ru import emails as ru_emails
from .ru import errors as ru_errors
from .ru import events as ru_events
from .ru import providers as ru_providers
from .ru import system as ru_system
from .ru import templates as ru_templates
from .ru import validation as ru_validation
from .vi import assets as vi_assets
from .vi import emails as vi_emails
from .vi import errors as vi_errors
from .vi import events as vi_events
from .vi import providers as vi_providers
from .vi import system as vi_system
from .vi import templates as vi_templates
from .vi import validation as vi_validation
from .zh import assets as zh_assets
from .zh import emails as zh_emails
from .zh import errors as zh_errors
from .zh import events as zh_events
from .zh import providers as zh_providers
from .zh import system as zh_system
from .zh import templates as zh_templates
from .zh import validation as zh_validation

logger = logging.getLogger(__name__)

DEFAULT_LOCALE = "zh"
SUPPORTED_LOCALES = ["zh", "en", "vi", "ru"]

LOCALE_LANGUAGE_MAP: dict[str, str] = {
    "zh": "中文",
    "en": "English",
    "vi": "Tiếng Việt",
    "ru": "Русский",
}

MESSAGES: dict[str, dict[str, str]] = {
    "zh": {
        **zh_errors.MESSAGES,
        **zh_events.MESSAGES,
        **zh_system.MESSAGES,
        **zh_emails.MESSAGES,
        **zh_providers.MESSAGES,
        **zh_templates.MESSAGES,
        **zh_assets.MESSAGES,
        **zh_validation.MESSAGES,
    },
    "en": {
        **en_errors.MESSAGES,
        **en_events.MESSAGES,
        **en_system.MESSAGES,
        **en_emails.MESSAGES,
        **en_providers.MESSAGES,
        **en_templates.MESSAGES,
        **en_assets.MESSAGES,
        **en_validation.MESSAGES,
    },
    "vi": {
        **vi_errors.MESSAGES,
        **vi_events.MESSAGES,
        **vi_system.MESSAGES,
        **vi_emails.MESSAGES,
        **vi_providers.MESSAGES,
        **vi_templates.MESSAGES,
        **vi_assets.MESSAGES,
        **vi_validation.MESSAGES,
    },
    "ru": {
        **ru_errors.MESSAGES,
        **ru_events.MESSAGES,
        **ru_system.MESSAGES,
        **ru_emails.MESSAGES,
        **ru_providers.MESSAGES,
        **ru_templates.MESSAGES,
        **ru_assets.MESSAGES,
        **ru_validation.MESSAGES,
    },
}


def _(key: str, locale: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
    """Translate a message key to the given locale."""
    if key in {"image_reference_images_exceeded", "video_reference_images_exceeded"} and "names" not in kwargs:
        limit, count = kwargs.get("limit"), kwargs.get("count")
        if isinstance(limit, int) and isinstance(count, int):
            kwargs["names"] = f"#{limit + 1}" if count == limit + 1 else f"#{limit + 1}–#{count}"
    msg_map = MESSAGES.get(locale, MESSAGES[DEFAULT_LOCALE])
    msg = msg_map.get(key, MESSAGES[DEFAULT_LOCALE].get(key, key))
    if key == "image_reference_images_exceeded" and kwargs.get("previous_storyboard"):
        msg += " " + msg_map["previous_storyboard_limit_hint"]
    try:
        return msg.format(**kwargs)
    except KeyError, ValueError, IndexError, TypeError:
        logger.warning("i18n format failed for key=%s locale=%s", key, locale, exc_info=True)
        return msg


_GENERATION_INPUT_SUBJECT_PARAMS: dict[str, str] = {
    "script_prompt_pending": "segment_id",
    "asset_description_required": "name",
    "derivative_description_required": "name",
    "derivative_owner_sheet_missing": "name",
}

_GENERATION_INPUT_LIST_CODES = frozenset(
    {"reference_asset_unregistered", "reference_asset_missing", "asset_original_missing"}
)


def _format_gap_target(asset_type: object, name: str, translate: Callable[..., str]) -> str:
    if isinstance(asset_type, str) and asset_type in ASSET_TYPES:
        return translate(
            "gap_asset_label",
            asset_type=localize_asset_type(asset_type, translate),
            name=name,
        )
    if isinstance(asset_type, str) and asset_type:
        return f"{asset_type}: {name}"
    return name


def generation_input_gaps(key: str, params: Mapping[str, Any]) -> list[Any] | None:
    gaps = params.get("gaps")
    if isinstance(gaps, list):
        return gaps
    missing = params.get("missing")
    if key == "reference_asset_missing" and isinstance(missing, (list, tuple)) and missing:
        extracted: list[dict[str, object]] = []
        for entry in missing:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                return None
            asset_type, name = entry
            if not isinstance(name, str):
                return None
            extracted.append({"code": key, "asset_type": asset_type, "name": name})
        return extracted
    return None


def render_message(key: str, params: Mapping[str, Any], translate: Callable[..., str], names: DisplayNames) -> str:
    """按请求语言渲染一条带参数的失败文案，供应商与模型 ID 换成 ``names`` 里的显示名。"""
    return translate(key, **names.apply(params))


def render_generation_input_error(
    key: str, params: Mapping[str, Any], translate: Callable[..., str], names: DisplayNames
) -> str:
    """Render generation-input gaps with localized asset labels while preserving machine codes.

    Provider and model IDs in ``params`` render as display names from ``names``.
    """
    params = names.apply(params)
    gaps = generation_input_gaps(key, params)
    if not isinstance(gaps, list):
        return translate(key, **params)
    grouped: dict[str, list[str]] = {}
    missing_product_image = False
    for gap in gaps:
        if not isinstance(gap, dict):
            return translate(key, **params)
        code, name, asset_type = gap.get("code"), gap.get("name"), gap.get("asset_type")
        if (
            not isinstance(code, str)
            or (code not in _GENERATION_INPUT_SUBJECT_PARAMS and code not in _GENERATION_INPUT_LIST_CODES)
            or not isinstance(name, str)
        ):
            return translate(key, **params)
        text = (
            name
            if code in _GENERATION_INPUT_SUBJECT_PARAMS or code == "reference_asset_unregistered"
            else _format_gap_target(asset_type, name, translate)
        )
        if code == "reference_asset_missing" and asset_type == "product":
            missing_product_image = True
        grouped.setdefault(code, []).append(text)
    if not grouped or next(iter(grouped)) != key:
        return translate(key, **params)
    omitted = params.get("gaps_omitted")
    omitted_count = omitted if type(omitted) is int and omitted > 0 else 0
    if (
        omitted_count > 0
        and len(grouped) == 1
        and key in _GENERATION_INPUT_LIST_CODES
        and isinstance(params.get("missing_text"), str)
        and params["missing_text"].strip()
    ):
        missing_text = params["missing_text"]
        message = (
            "reference_asset_missing_with_product"
            if key == "reference_asset_missing" and (missing_product_image or "product: " in missing_text)
            else key
        )
        return translate(message, missing_text=missing_text)
    list_sep = translate("gap_list_separator")
    details = []
    for code, targets in grouped.items():
        if (subject := _GENERATION_INPUT_SUBJECT_PARAMS.get(code)) is not None:
            details.append(translate(code, **{subject: targets[0]}))
        else:
            message = (
                "reference_asset_missing_with_product"
                if code == "reference_asset_missing" and missing_product_image
                else code
            )
            details.append(translate(message, missing_text=list_sep.join(targets)))
    summary = (
        details[0]
        if len(details) == 1
        else translate("generation_input_multiple_gaps", details=translate("gap_multiple_separator").join(details))
    )
    if omitted_count > 0:
        return translate("generation_input_gaps_omitted", summary=summary, count=omitted_count)
    return summary


def translate_or(key: str, fallback: str, locale: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
    """Translate ``key``, falling back to ``fallback`` when no locale defines it.

    目录类文案（供应商名）多数是各语言通用的专有名词，只有非拉丁写法的条目需要
    译名表。未登记的键返回数据源里的原名，而不是 ``_()`` 的裸键回退——后者会把
    "OpenAI" 变成 "provider_name_openai"。
    """
    if key not in MESSAGES[DEFAULT_LOCALE]:
        return fallback
    return _(key, locale=locale, **kwargs)
