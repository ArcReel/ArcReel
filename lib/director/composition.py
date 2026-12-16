"""正式分镜上的构图引用及受管内容地址。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from lib.director.scene import MAX_OBJECTS, Identifier, ProxyColor
from lib.infra.content_digest import CONTENT_DIGEST_RE

type Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class CompositionMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    object_id: Identifier
    proxy: ProxyColor
    name: str = Field(min_length=1, max_length=512)


class CompositionRef(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal[1]
    scene_digest: Digest
    image_digest: Digest
    camera_id: Identifier
    aspect_ratio: str = Field(pattern=r"^[1-9][0-9]{0,3}:[1-9][0-9]{0,3}$")
    mapping: list[CompositionMapping] = Field(max_length=MAX_OBJECTS)

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("invalid composition version")
        return value

    @model_validator(mode="after")
    def distinct_proxies(self) -> Self:
        if len({m.object_id for m in self.mapping}) != len(self.mapping) or len(
            {m.proxy.lower() for m in self.mapping}
        ) != len(self.mapping):
            raise ValueError("ambiguous composition mapping")
        return self


def composition_image_path(image_digest: str) -> str:
    if not CONTENT_DIGEST_RE.fullmatch(image_digest):
        raise ValueError("invalid image digest")
    return f"director/snapshots/{image_digest}.png"


def composition_scene_path(scene_digest: str) -> str:
    if not CONTENT_DIGEST_RE.fullmatch(scene_digest):
        raise ValueError("invalid scene digest")
    return f"director/snapshots/{scene_digest}.json"
