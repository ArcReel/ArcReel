"""全局媒体默认模型只在首次配置时补缺，推荐变化时只提示（ADR 0013）。

自定义供应商按模型顺序挑选可调用的模型，优先选该供应商标为默认的模型。

内置供应商按媒体类型取目录中排名第一的可调用官方模型作为推荐，运行时解析不读它。推荐进入用户设置只有三个入口：

- 升级后首次启动时一次性固化：没有全局默认模型设置的媒体类型，写入升级前的版本在这一刻会自动选中的模型
  （:func:`freeze_effective_defaults`，升级前的推荐见 :mod:`lib.config.pre_upgrade_recommendations`）。
- 固化完成之后，供应商首次配置（第一个凭证生效）时，这个媒体类型的全局默认模型还没有设置，就写入推荐模型
  （:func:`seed_provider_recommendations`）。
- 用户在推荐变化的提示上选择改用（:func:`acknowledge_recommendation`）。

提示的判据是「已知推荐」：固化、首次配置或确认时，每个供应商在各媒体类型下记一条推荐模型，各占一个全局设置
（``recommendation_seen:<provider>:<media_type>``），互不覆盖。之后推荐与记下的不同，就在全局默认模型旁提示，
改不改由用户决定（:func:`recommendation_changes`）。固化是否完成另记在 ``default_models_frozen``，只由成功的固化写入，
值是升级前的选择还原不了的媒体类型：运行时这些媒体类型不落到自定义供应商默认模型（:func:`auto_fallback_allowed`）。
"""

import json
import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.audio_profiles import AudioCapabilities
from lib.backends.providers import is_custom_provider
from lib.catalog import builtin_models
from lib.config import pre_upgrade_recommendations
from lib.config.model_setting_keys import GLOBAL_MODEL_SETTING_KEYS
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.repository import SystemSettingRepository
from lib.config.resolver import ProviderModel, split_provider_model_pair
from lib.config.tts import builtin_audio_profile
from lib.infra.api_errors import UnprocessableError
from lib.speech.narration_config import parse_tts_backend

logger = logging.getLogger(__name__)

SEEN_KEY_PREFIX = "recommendation_seen:"

FROZEN_SETTING_KEY = "default_models_frozen"

GLOBAL_DEFAULT_KEYS: dict[str, str] = {
    "image": "default_image_backend",
    "video": "default_video_backend",
    "audio": "default_audio_backend",
}


@dataclass(frozen=True)
class RecommendationChange:
    """一处推荐变化：``provider_id`` 在 ``media_type`` 下现在推荐 ``recommended_model``。

    ``current`` 是这个媒体类型的全局默认模型（``provider/model``），没有设置时为 ``None``。
    """

    media_type: str
    provider_id: str
    recommended_model: str
    current: str | None


def _seen_key(provider_id: str, media_type: str) -> str:
    return f"{SEEN_KEY_PREFIX}{provider_id}:{media_type}"


async def _read_seen(repo: SystemSettingRepository) -> dict[tuple[str, str], str]:
    seen: dict[tuple[str, str], str] = {}
    for key, model in (await repo.get_prefixed(SEEN_KEY_PREFIX)).items():
        provider_id, _, media_type = key.removeprefix(SEEN_KEY_PREFIX).partition(":")
        seen[(provider_id, media_type)] = model
    return seen


# 与全局设置一次保存多个媒体类型时的写入顺序一致，避免并发配置反向取锁。
DEFAULT_MODEL_SEED_ORDER = ("audio", "video", "image")


async def _recommendations(session: AsyncSession, provider_id: str) -> dict[str, str]:
    """供应商当前各媒体类型下可用的推荐模型：已下线、被用户停用或低于最低应用版本的不算。"""
    found: dict[str, str] = {}
    for media_type in DEFAULT_MODEL_SEED_ORDER:
        model = await builtin_models.recommended_builtin_model(session, provider_id, media_type)
        if model is not None:
            found[media_type] = model
    return found


async def is_frozen(session: AsyncSession) -> bool:
    """升级固化是否已完成。"""
    return await SystemSettingRepository(session).get(FROZEN_SETTING_KEY, "") != ""


def auto_fallback_allowed(frozen_marker: str, media_type: str) -> bool:
    """没有任何默认模型设置时，这个媒体类型能否落到自定义供应商的默认模型。

    ``frozen_marker`` 是 :data:`FROZEN_SETTING_KEY` 的值。固化完成、且升级前的选择能还原时才可以：旧版本在这里会
    选内置模型的，固化已把它写进全局默认模型；会落到自定义默认的，新版本照旧。固化没完成或还原不了时，落到
    自定义默认可能就是换了模型，改为报错，由用户选择默认模型。
    """
    if not frozen_marker:
        return False
    try:
        unknown = json.loads(frozen_marker)
    except ValueError:
        return False
    return isinstance(unknown, list) and media_type not in unknown


def _audio_profile(provider: str, model: str) -> AudioCapabilities:
    try:
        return builtin_audio_profile(provider, model)
    except ValueError:
        return AudioCapabilities()


async def _default_already_covered(repo: SystemSettingRepository, key: str) -> bool:
    if split_provider_model_pair(await repo.get(key)) is not None:
        return True
    overrides = [await repo.get(k) for k in GLOBAL_MODEL_SETTING_KEYS if k.startswith(f"{key}_")]
    return bool(overrides) and all(split_provider_model_pair(value) for value in overrides)


async def _write_default(
    repo: SystemSettingRepository, media_type: str, provider: str, model: str, *, only_if_empty: bool = False
) -> Literal["written", "preserved", "unusable"]:
    key = GLOBAL_DEFAULT_KEYS[media_type]
    profile = _audio_profile(provider, model) if media_type == "audio" and not is_custom_provider(provider) else None
    if profile and (not profile.supports_narration_tts or not profile.accepts_voice(profile.first_voice)):
        return "unusable"
    await repo.lock_setting(key)
    if only_if_empty and await _default_already_covered(repo, key):
        return "preserved"
    if media_type == "audio":
        # 自定义端点可能要求用户填写音色，不能沿用之前无模型时残留的旁白参数。
        await repo.upsert("narration_voice", profile.first_voice if profile else "")
        await repo.upsert("narration_direction", "")
        await repo.upsert("narration_speed", "")
    await repo.upsert(key, ProviderModel(provider, model).pair_key)
    return "written"


async def needs_default_model_seed(session: AsyncSession, media_type: str) -> bool:
    """升级固化完成后，该媒体类型的全局默认模型或用途层是否仍有空缺。"""
    if media_type not in GLOBAL_DEFAULT_KEYS or not await is_frozen(session):
        return False
    return not await _default_already_covered(SystemSettingRepository(session), GLOBAL_DEFAULT_KEYS[media_type])


async def seed_default_model_if_empty(
    session: AsyncSession,
    media_type: str,
    provider_id: str,
    model_id: str,
    *,
    bucket: str | None = None,
) -> bool:
    """为已可调用的模型补全空缺的全局默认值或用途层。仅实际写入时返回真，由调用方提交事务。"""
    if media_type not in GLOBAL_DEFAULT_KEYS or not await is_frozen(session):
        return False
    repo = SystemSettingRepository(session)
    if bucket is None:
        result = await _write_default(repo, media_type, provider_id, model_id, only_if_empty=True)
        return result == "written"
    key = GLOBAL_DEFAULT_KEYS[media_type]
    bucket_key = f"{key}_{bucket}"
    if bucket_key not in GLOBAL_MODEL_SETTING_KEYS:
        return False
    await repo.lock_setting(key)
    if (
        split_provider_model_pair(await repo.get(key)) is not None
        or split_provider_model_pair(await repo.get(bucket_key)) is not None
    ):
        return False
    await repo.upsert(bucket_key, ProviderModel(provider_id, model_id).pair_key)
    return True


async def _complete_frozen_audio_group(repo: SystemSettingRepository) -> None:
    marker = "global_tts_group_upgraded"
    if await repo.get(marker):
        return
    pair = parse_tts_backend(await repo.get("default_audio_backend"))
    if pair:
        profile = _audio_profile(*pair)
        voice = (await repo.get("narration_voice")).strip()
        if not profile.accepts_voice(voice):
            await repo.upsert("narration_voice", profile.first_voice)
    else:
        await repo.delete("narration_voice")
        await repo.delete("narration_speed")
        await repo.delete("narration_direction")
    await repo.upsert(marker, "1")


async def seed_provider_recommendations(session: AsyncSession, provider_id: str) -> None:
    """供应商首次配置：全局默认模型还没有设置的媒体类型写入它的推荐模型，并为还没有记录的媒体类型记下推荐。

    已有设置不覆盖；已记下的推荐也不覆盖，凭证删除重建不会吞掉还没处理的推荐变化。升级固化还没完成时
    什么都不写：固化按升级前的口径挑模型，先写入的推荐会抢在它前面。由调用方提交事务。
    """
    if provider_id not in PROVIDER_REGISTRY:
        return
    if not await is_frozen(session):
        logger.warning("默认模型的升级固化还没完成，暂不写入 %s 的推荐模型", provider_id)
        return
    repo = SystemSettingRepository(session)
    for media_type, model in (await _recommendations(session, provider_id)).items():
        if await _write_default(repo, media_type, provider_id, model, only_if_empty=True) == "unusable":
            continue
        await repo.insert_if_absent(_seen_key(provider_id, media_type), model)


async def freeze_effective_defaults(session: AsyncSession) -> None:
    """一次性固化：没有全局默认模型设置的媒体类型，写入升级前的版本会自动选中的内置模型。

    只应用升级后首次启动时算定的结果（:mod:`lib.config.pre_upgrade_recommendations`），不重新读凭证、目录或停用
    状态：首次固化失败、重试之前用户新加的凭证不会抢在升级前的选择前面。旧版本会落到自定义供应商默认模型的，
    不写入，运行时仍按同一规则挑选；还原不了的留空，写进完成标记，运行时报错并提示选择默认模型。同时把算定时
    已配置供应商的推荐记为已知推荐，之后推荐与它不同就提示；还原不了的媒体类型不记，提示会建议设为默认。

    已完成过就不做任何事。升级前的结果还没记下时抛 ``RuntimeError``，下次启动重试。成功后写完成标记并提交事务。
    """
    repo = SystemSettingRepository(session)
    if await is_frozen(session):
        await _complete_frozen_audio_group(repo)
        await session.commit()
        return
    table = await pre_upgrade_recommendations.load(session)
    if table is None:
        raise RuntimeError("升级前的推荐模型还没有记下，默认模型的固化留到下次启动")
    unknown: list[str] = []
    for media_type, key in GLOBAL_DEFAULT_KEYS.items():
        if split_provider_model_pair(await repo.get(key)) is not None:
            continue
        pick = table.auto_pick(media_type)
        if pick.kind == "unknown":
            unknown.append(media_type)
            logger.warning("还原不了升级前 %s 的自动选择，%s 留空，运行时也不落到自定义默认模型", media_type, key)
        elif pick.kind == "builtin" and pick.provider_id is not None and pick.model is not None:
            await repo.upsert(key, ProviderModel(pick.provider_id, pick.model).pair_key)
            logger.info("固化默认模型：%s = %s/%s", key, pick.provider_id, pick.model)
    for provider_id in table.ready:
        for media_type in GLOBAL_DEFAULT_KEYS:
            model = table.model(provider_id, media_type)
            if model is not None and media_type not in unknown:
                await repo.insert_if_absent(_seen_key(provider_id, media_type), model)
    await repo.upsert(FROZEN_SETTING_KEY, json.dumps(unknown))
    await _complete_frozen_audio_group(repo)
    await session.commit()


async def recommendation_changes(session: AsyncSession) -> list[RecommendationChange]:
    """推荐变化的提示，每个媒体类型至多一条。

    - 全局默认模型是某个内置供应商的模型：这个供应商现在的推荐与它不同，且不是已知推荐时提示。
    - 没有全局默认模型：按注册顺序第一个已配置、推荐不是已知推荐的内置供应商提示。
    """
    repo = SystemSettingRepository(session)
    seen = await _read_seen(repo)
    settings = await repo.get_all()
    ready: tuple[str, ...] | None = None
    changes: list[RecommendationChange] = []
    for media_type, key in GLOBAL_DEFAULT_KEYS.items():
        current = settings.get(key, "")
        if pair := split_provider_model_pair(current):
            provider_id, model = pair
            if provider_id not in PROVIDER_REGISTRY:
                continue
            recommended = await builtin_models.recommended_builtin_model(session, provider_id, media_type)
            if recommended is not None and recommended != model and recommended != seen.get((provider_id, media_type)):
                changes.append(RecommendationChange(media_type, provider_id, recommended, current))
            continue
        if ready is None:
            ready = await pre_upgrade_recommendations.ready_builtin_providers(session)
        for provider_id in ready:
            recommended = await builtin_models.recommended_builtin_model(session, provider_id, media_type)
            if recommended is not None and recommended != seen.get((provider_id, media_type)):
                changes.append(RecommendationChange(media_type, provider_id, recommended, None))
                break
    return changes


class StaleRecommendationError(ValueError):
    """要确认的推荐模型已不是供应商当前的推荐（推荐在提示之后又变了）。"""


async def acknowledge_recommendation(
    session: AsyncSession, provider_id: str, media_type: str, model: str, *, apply: bool
) -> None:
    """用户处理了一条推荐变化：记下这个推荐；``apply`` 为真时同时把它设为这个媒体类型的全局默认模型。

    每条已知推荐各占一个设置、单条语句写入，并发确认不同媒体类型互不覆盖。``model`` 不是供应商当前的推荐时抛
    :class:`StaleRecommendationError`，什么都不改。由调用方提交事务。
    """
    if media_type not in GLOBAL_DEFAULT_KEYS:
        raise StaleRecommendationError(media_type)
    recommended = await builtin_models.recommended_builtin_model(session, provider_id, media_type)
    if recommended is None or recommended != model:
        raise StaleRecommendationError(model)
    repo = SystemSettingRepository(session)
    if apply and await _write_default(repo, media_type, provider_id, model) == "unusable":
        raise UnprocessableError("narration_tts_voice_required")
    await repo.upsert(_seen_key(provider_id, media_type), model)


__all__ = [
    "DEFAULT_MODEL_SEED_ORDER",
    "FROZEN_SETTING_KEY",
    "GLOBAL_DEFAULT_KEYS",
    "SEEN_KEY_PREFIX",
    "RecommendationChange",
    "StaleRecommendationError",
    "acknowledge_recommendation",
    "auto_fallback_allowed",
    "freeze_effective_defaults",
    "is_frozen",
    "needs_default_model_seed",
    "recommendation_changes",
    "seed_default_model_if_empty",
    "seed_provider_recommendations",
]
