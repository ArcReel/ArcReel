"""项目内跨视图定位与写入来源。目标由所属项目限定，版本指向对象自身的修订。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

type Identifier = Annotated[str, Field(min_length=1)]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _Target(_Record):
    version: Identifier | int | None = None


class EpisodeTarget(_Target):
    kind: Literal["episode"] = "episode"
    episode_id: PositiveInt


class ShotTarget(_Target):
    kind: Literal["shot"] = "shot"
    episode_id: PositiveInt
    shot_id: Identifier
    shot_number: str | None = None  # 仅显示，不能拿它拼接 ID。


class AssetTarget(_Target):
    kind: Literal["asset"] = "asset"
    asset_type: Literal["character", "scene", "prop", "product"]
    asset_id: Identifier  # 项目内规范键，角色造型使用「基础造型名/造型名」。


class TimelineTarget(_Target):
    kind: Literal["timeline"] = "timeline"
    episode_id: PositiveInt
    timeline_id: Identifier


class ClipTarget(_Target):
    kind: Literal["clip"] = "clip"
    episode_id: PositiveInt
    timeline_id: Identifier
    clip_id: Identifier


class SessionTarget(_Target):
    kind: Literal["session"] = "session"
    session_id: Identifier


class ApprovalTarget(_Target):
    kind: Literal["approval"] = "approval"
    session_id: Identifier
    approval_id: Identifier


type FocusTarget = Annotated[
    EpisodeTarget | ShotTarget | AssetTarget | TimelineTarget | ClipTarget | SessionTarget | ApprovalTarget,
    Field(discriminator="kind"),
]


class WindowSource(_Record):
    kind: Literal["webui"] = "webui"
    window_id: Identifier | None = None


class AgentSource(_Record):
    kind: Literal["agent"] = "agent"
    session_id: Identifier


class McpSource(_Record):
    kind: Literal["mcp"] = "mcp"


class WorkerSource(_Record):
    kind: Literal["worker"] = "worker"
    task_id: Identifier | None = None


class UnknownSource(_Record):
    kind: Literal["unknown"] = "unknown"


type ChangeSource = Annotated[
    WindowSource | AgentSource | McpSource | WorkerSource | UnknownSource, Field(discriminator="kind")
]
