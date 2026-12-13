"""本集与整本共用的原文格式。"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.infra.text_utils import normalize_newlines

SOURCE_TEXT_SUFFIXES = {".txt", ".md"}


def is_episode_filename(name: str) -> bool:
    return re.fullmatch(r"episode_[0-9]+\.txt", name, re.IGNORECASE) is not None


class EpisodeOutline(BaseModel):
    """drama 分集大纲：故事节点 + 下集预告语（由规划工具产出）。"""

    model_config = ConfigDict(extra="forbid")

    story_beats: list[str] = Field(default_factory=list)
    next_episode_teaser: str | None = None


def normalize_source_text(text: str) -> str:
    return unicodedata.normalize("NFC", normalize_newlines(text))


@dataclass
class SourceDoc:
    """整本源文的一个文件：项目根相对 POSIX 路径 + 归一化全文。"""

    rel_path: str
    text: str


def parse_positive_episode_num(value: Any) -> int | None:
    if isinstance(value, str) and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None
