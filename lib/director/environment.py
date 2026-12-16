"""片场环境只记录项目内的内容地址和渲染参数，不能携带路径或下载地址。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

MODEL_PATTERN = r"^[0-9a-f]{64}\.glb$"
PANORAMA_PATTERN = r"^[0-9a-f]{64}\.(png|jpg)$"


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Crowd(_Settings):
    rows: int = Field(default=3, ge=1, le=20)
    columns: int = Field(default=6, ge=1, le=20)
    spacing: float = Field(default=1.2, ge=0.5, le=10)
    x: float = Field(default=0, ge=-1000, le=1000)
    z: float = Field(default=-3, ge=-1000, le=1000)


class DirectorEnvironment(_Settings):
    model: Annotated[str, Field(pattern=MODEL_PATTERN)] | None = None
    scale: float = Field(default=1.0, ge=0.01, le=1000)
    panorama: Annotated[str, Field(pattern=PANORAMA_PATTERN)] | None = None
    rotation: float = Field(default=0.0, ge=-180, le=180)
    brightness: float = Field(default=1.0, ge=0, le=4)
    light: float = Field(default=1.0, ge=0, le=4)
    crowd: Crowd | None = None
