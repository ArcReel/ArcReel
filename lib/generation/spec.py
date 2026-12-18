"""Immutable generation inputs and target overrides shared by admission and execution."""

from collections import ChainMap
from collections.abc import Mapping
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.infra.api_errors import BadRequestError

# Per-submission overrides are persisted in each queue payload and restored on claim.
generation_options: ContextVar[Mapping[str, Any]] = ContextVar("generation_options", default=MappingProxyType({}))


def request_settings(project: dict, options: dict | None = None) -> dict:
    opts = generation_options.get() if options is None else options
    if not opts:
        return project
    if opts.get("media_type") == "audio":
        return {**project, "audio_backend": opts["model"]} if opts.get("model") else project
    video = opts.get("media_type") == "video"
    media = "video" if video else "image"
    overrides = {media + "_" + key: opts[key] for key in ("model", "resolution") if key in opts}
    view = TargetOverrides.model_validate(overrides).settings(project)
    slots = {
        key: opts[field]
        for key, field in (("aspect_ratio", "aspect_ratio"), ("video_generate_audio", "generate_audio"))
        if field in opts
    }
    return cast(dict, ChainMap(slots, view)) if slots else view


ExecutionScope = Literal["project", "global"]


class ReferenceInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal[
        "material",
        "project_path",
        "global_material",
        "asset_sheet",
        "storyboard",
        "end_frame",
        "start_frame",
        "extra_ref",
        "style_reference",
    ]
    locator: str | None = None
    material_id: str | None = None
    role: str | None = None
    label: str | None = None

    @property
    def slot(self) -> str:
        return {"start_frame": "start_image", "end_frame": "end_image"}.get(
            self.role or self.kind, self.role or "reference_image"
        )


class TargetOverrides(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)
    image_model: str | None = Field(default=None, min_length=1)
    image_resolution: str | None = Field(default=None, min_length=1)
    video_model: str | None = Field(default=None, min_length=1)
    video_resolution: str | None = Field(default=None, min_length=1)

    @field_validator("image_model", "image_resolution", "video_model", "video_resolution", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def settings(self, project: dict) -> dict:
        """Read-through adapter for existing bucket resolvers. Keep project data shared."""
        slots: dict[str, Any] = {}
        for media, buckets in (("image", ("t2i", "i2i")), ("video", ("t2v", "i2v", "r2v"))):
            if model := getattr(self, media + "_model"):
                if media == "video":
                    slots["video_backend"] = model
                slots.update({media + "_provider_" + bucket: model for bucket in buckets})
            if resolution := getattr(self, media + "_resolution"):
                slots["_target_" + media + "_resolution"] = resolution
        return cast(dict, ChainMap(slots, project)) if slots else project


def resolve_target_settings(project: dict, item: Mapping[str, Any]) -> dict:
    return request_settings(TargetOverrides.model_validate(item).settings(project))


class GenerationSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    scope_kind: ExecutionScope
    project_name: str | None = None
    media_type: Literal["image", "video"]
    task_type: str
    model: str = Field(pattern=r"^[^/]+/.+$")
    resolution: str | None = None
    quality: str | None = None
    aspect_ratio: str = "16:9"
    duration_seconds: int | None = Field(default=None, ge=1)
    generate_audio: bool | None = None
    prompt: str
    references: tuple[ReferenceInput, ...] = ()
    count: int = Field(1, ge=1, le=8, strict=True)
    extra_ref_material_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def valid_scope(self) -> Self:
        if (self.scope_kind == "project" and not self.project_name) or (
            self.scope_kind == "global" and self.project_name is not None
        ):
            raise ValueError("scope and project mismatch")
        return self

    @property
    def provider_id(self) -> str:
        return self.model.split("/", 1)[0]

    @property
    def model_id(self) -> str:
        return self.model.split("/", 1)[1]

    @classmethod
    def formal(
        cls, *, project_name: str, task_type: str, media_type: Literal["image", "video"], model: str, **params: Any
    ) -> Self:
        from lib.generation.generation_queue import claimed_media_task

        task = claimed_media_task.get() or {}
        return cls(
            scope_kind="project",
            project_name=project_name,
            media_type=media_type,
            task_type=task.get("task_type", task_type),
            model=model,
            count=(task.get("payload") or {}).get("count", 1),
            **params,
        )

    def request_identity(self, basis: str | None) -> list[Any]:
        """Keep ADR 0010's on-disk shape. Count and seed remain separate task options."""
        return [self.provider_id, self.model_id, [self.resolution, self.quality], basis]

    def check_references(self, limit: int | None) -> None:
        count = sum(ref.slot == "reference_image" for ref in self.references) + len(self.extra_ref_material_ids)
        if limit is not None and count > limit:
            names = [
                r.label or r.material_id or r.locator or r.kind for r in self.references if r.slot == "reference_image"
            ]
            names.extend(self.extra_ref_material_ids)
            raise BadRequestError(
                f"{self.media_type}_reference_images_exceeded",
                model=self.model,
                count=count,
                limit=limit,
                names=", ".join(names[limit:]),
            )


def asset_settings(project: dict, kind: str, resource_id: str) -> dict:
    from lib.generation.asset_admission import asset_task_target
    from lib.project.asset_derivatives import derivative_table
    from lib.project.asset_types import BUCKET_KEY

    target = asset_task_target(kind, None, resource_id)
    if not target:
        return project
    entry = project.get(BUCKET_KEY[target.asset_type], {}).get(target.name, {})
    if target.derivative:
        entry = derivative_table(entry).get(target.derivative, {})
    return resolve_target_settings(project, entry)
