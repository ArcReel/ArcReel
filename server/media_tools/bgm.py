"""BGM 条目数据模型与摘要渲染（供 ``get_timeline(view=bgm)`` 共用）。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class BgmListItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    duration: float


def bgm_list_summary(items: tuple[BgmListItem, ...]) -> str:
    if not items:
        return "项目里还没有 BGM；BGM 由创作者在剪辑视图的 BGM 轨上传"
    return "\n".join(f"- {item.id}「{item.name}」{item.duration} 秒" for item in items)


__all__ = ["BgmListItem", "bgm_list_summary"]
