"""项目管理路由的请求与响应模型及字段校验器。"""

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

from lib.agent.profile_manifest import ContentMode
from lib.db import async_session_factory
from lib.episode.episode_target_duration import (
    MAX_EPISODE_TARGET_DURATION,
    MIN_EPISODE_TARGET_DURATION,
    is_valid_episode_target_duration,
)
from lib.project.project_migration_report import MigrationReport
from lib.project.project_summary import (
    EpisodeProductionStatus,
    EpisodeScriptStatus,
    EpisodesSummary,
)
from lib.speech.narration_config import (
    POST_PRODUCTION,
    NarrationDelivery,
)
from lib.speech.speech_rate import MAX_SPEECH_RATE_UPS, MIN_SPEECH_RATE_UPS, is_valid_speech_rate
from server.http.i18n import Translator

router = APIRouter()


async def validate_project_text_reasoning(project: dict) -> None:
    from lib.config.service import ConfigService
    from server.routers._validators import validate_text_tier_reasoning_efforts

    async with async_session_factory() as session:
        settings = await ConfigService(session).get_all_settings()
        await validate_text_tier_reasoning_efforts(session, settings=settings, project=project)


def _reject_bool_speech_rate(value: object) -> object:
    """布尔不是语速：Pydantic 非严格模式会把 JSON ``true`` 折成 1.0、``false`` 折成 0.0。

    真相源与数据校验器都把 bool 判为脏值，写入侧若放行，落库后的 1.0 已无从辨认原本是布尔，
    而 0.0 又会被当成「未填」跳过写入——同一类输入两种结局。在进入区间校验前直接拒。
    """
    if isinstance(value, bool):
        raise ValueError("speech rate must be a number, not a boolean")
    return value


SpeechRateOverride = Annotated[float | None, BeforeValidator(_reject_bool_speech_rate)]


def validated_episode_target_duration(value: int, _t: Translator) -> int:
    """把创建 / PATCH 传入的单集目标时长收进硬区间，越界即 422。

    区间与 ``lib.episode.episode_target_duration`` 的读时守卫、``patch_project`` 的强制转换、
    前端输入校验同一把尺（``is_valid_episode_target_duration``），不在这里另写边界数字。
    """
    if not is_valid_episode_target_duration(value):
        raise HTTPException(
            status_code=422,
            detail=_t(
                "episode_target_duration_out_of_range",
                min=MIN_EPISODE_TARGET_DURATION,
                max=MAX_EPISODE_TARGET_DURATION,
            ),
        )
    return value


def validated_speech_rate(value: float, _t: Translator) -> float:
    """把创建 / PATCH 传入的口播语速估算收进硬区间，越界即 422。

    区间与 ``lib.speech.speech_rate`` 的读时守卫、前端输入校验同一把尺（``is_valid_speech_rate``），
    不在这里另写边界数字。
    """
    rate = float(value)
    if not is_valid_speech_rate(rate):
        raise HTTPException(
            status_code=422, detail=_t("speech_rate_out_of_range", min=MIN_SPEECH_RATE_UPS, max=MAX_SPEECH_RATE_UPS)
        )
    return rate


class CreateProjectRequest(BaseModel):
    from_idea: bool = False
    name: str | None = None
    title: str | None = None
    style: str | None = ""
    content_mode: ContentMode | None = "narration"
    aspect_ratio: str | None = "9:16"
    default_duration: int | None = None
    episode_target_duration: int | None = None
    target_duration: int | None = Field(default=None, gt=0)
    brief: str | None = None
    generation_mode: Literal["storyboard", "reference_video"]
    speech_rate_units_per_second: SpeechRateOverride = None
    style_template_id: str | None = None
    video_backend: str | None = None
    video_provider_i2v: str | None = None
    video_provider_r2v: str | None = None
    image_provider_t2i: str | None = None
    image_provider_i2i: str | None = None
    default_image_backend: str | None = None
    text_backend_simple: str | None = None
    text_backend_complex: str | None = None
    default_text_backend: str | None = None
    text_reasoning_effort_simple: str | None = None
    text_reasoning_effort_complex: str | None = None
    model_settings: dict[str, dict[str, str | None]] | None = None
    narration_delivery: NarrationDelivery = POST_PRODUCTION
    audio_backend: str | None = None
    narration_voice: str | None = None
    narration_speed: float | None = None


class EpisodePatch(BaseModel):
    """单集更新请求体。仅包含可写字段；未声明字段会被忽略。"""

    model_config = ConfigDict(extra="ignore")
    episode: int
    script_file: str | None = None


def _reject_invalid_duration_type(value: object) -> object:
    if isinstance(value, (bool, float)):
        raise ValueError("duration must be an integer")
    return value


PatchDuration = Annotated[int | None, BeforeValidator(_reject_invalid_duration_type)]


class UpdateProjectRequest(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def reject_legacy_brief(cls, value: Any) -> Any:
        if isinstance(value, dict) and "brief" in value:
            raise ValueError("Use the episode source endpoint with its revision")
        return value

    title: str | None = None
    style: str | None = None
    aspect_ratio: str | None = None
    default_duration: PatchDuration = Field(default=None, gt=0)
    episode_target_duration: PatchDuration = None
    target_duration: PatchDuration = Field(default=None, gt=0)
    video_backend: str | None = None
    video_provider_i2v: str | None = None
    video_provider_r2v: str | None = None
    image_provider_t2i: str | None = None
    image_provider_i2i: str | None = None
    default_image_backend: str | None = None
    video_generate_audio: bool | None = None
    character_voice_binding: str | None = None
    narration_delivery: NarrationDelivery | None = None
    audio_backend: str | None = None
    narration_voice: str | None = None
    narration_speed: SpeechRateOverride = None
    speech_rate_units_per_second: SpeechRateOverride = None
    text_backend_simple: str | None = None
    text_backend_complex: str | None = None
    default_text_backend: str | None = None
    text_reasoning_effort_simple: str | None = None
    text_reasoning_effort_complex: str | None = None
    style_template_id: str | None = None
    clear_style_image: bool | None = None
    episodes: list[EpisodePatch] | None = None
    model_settings: dict[str, dict[str, str | None]] | None = None


class RegisteredCount(BaseModel):
    total: int
    available: int


class WorkspaceEpisode(BaseModel):
    episode: int
    script_status: EpisodeScriptStatus
    status: EpisodeProductionStatus
    item_count: int
    duration_seconds: int
    needs_replan: int
    videos: RegisteredCount
    storyboards: RegisteredCount


class WorkspaceSummary(BaseModel):
    currency: Literal["registered"] = "registered"
    needs_repair: bool
    repair_reason: str | None
    assets: dict[str, RegisteredCount]
    episodes_summary: EpisodesSummary | None = None
    episodes: list[WorkspaceEpisode]
    source_remaining: bool


class WorkspaceResponse(BaseModel):
    project: dict[str, Any]
    summary: WorkspaceSummary
    asset_fingerprints: dict[str, int]
    migration_report: MigrationReport | None = None


class InsertScriptItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_file: str
    base_revision: int = Field(ge=1, strict=True)
    after_id: str | None = Field(default=None, min_length=1)
    novel_text: str | None = None


class MoveScriptItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_file: str
    base_revision: int = Field(ge=1, strict=True)
    after_id: str | None = Field(min_length=1)


class UpdateSceneRequest(BaseModel):
    script_file: str
    base_revision: int = Field(ge=1, strict=True)
    updates: dict


class UpdateShotRequest(BaseModel):
    script_file: str
    base_revision: int = Field(ge=1, strict=True)
    updates: dict


class UpdateSegmentRequest(BaseModel):
    script_file: str
    base_revision: int = Field(ge=1, strict=True)
    duration_seconds: int | None = None
    segment_break: bool | None = None
    novel_text: str | None = None
    utterances: list[dict] | None = None
    image_model: str | None = None
    video_model: str | None = None
    video_resolution: str | None = None
    image_resolution: str | None = None
    extra_reference_materials: list[str] | None = None
    image_prompt: str | None = None
    video_prompt: str | None = None
    note: str | None = None
    characters_in_segment: list[str] | None = None
    scenes: list[str] | None = None
    props: list[str] | None = None


OverviewField = Literal["synopsis", "genre", "theme", "world_setting"]


class UpdateOverviewRequest(BaseModel):
    """故事设定的手动编辑。只提交改动的字段，并附上提交方读到的原值，过期即拒绝。"""

    model_config = ConfigDict(extra="forbid")

    synopsis: str | None = None
    genre: str | None = None
    theme: str | None = None
    world_setting: str | None = None
    base: dict[OverviewField, str] = Field(description="各改动字段在编辑前读到的值，未设置的字段为空字符串")

    def changes(self) -> dict[OverviewField, str]:
        values: dict[OverviewField, str | None] = {
            "synopsis": self.synopsis,
            "genre": self.genre,
            "theme": self.theme,
            "world_setting": self.world_setting,
        }
        return {field: value for field, value in values.items() if value is not None}

    @model_validator(mode="after")
    def check_base(self) -> UpdateOverviewRequest:
        changes = self.changes()
        if not changes:
            raise ValueError("至少提交一个故事设定字段")
        if set(changes) != set(self.base):
            raise ValueError("base 必须恰好覆盖本次提交的字段")
        return self


class UpdateEpisodeRequest(BaseModel):
    title: str


__all__ = [
    "CreateProjectRequest",
    "EpisodePatch",
    "InsertScriptItemRequest",
    "MoveScriptItemRequest",
    "PatchDuration",
    "RegisteredCount",
    "UpdateEpisodeRequest",
    "UpdateOverviewRequest",
    "UpdateProjectRequest",
    "UpdateSceneRequest",
    "UpdateSegmentRequest",
    "UpdateShotRequest",
    "WorkspaceEpisode",
    "WorkspaceResponse",
    "WorkspaceSummary",
    "validate_project_text_reasoning",
    "validated_episode_target_duration",
    "validated_speech_rate",
]
