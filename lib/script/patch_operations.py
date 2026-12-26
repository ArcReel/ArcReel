"""正式脚本的增量编辑操作。"""

from collections.abc import Mapping
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from lib.script.script_models import CharacterLine, PromptText, ShotModel, SourceAnchor, Utterance

Duration = Annotated[int, Field(strict=True, gt=0)]
MENTIONS = "用 @[资产名] 或 @[角色名/造型名] 提及已登记资产。"


class ShotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    duration_seconds: Duration | None = Field(default=None, description="按动作和发声时长估算的正整数秒，可暂缺")
    source_anchor: SourceAnchor | None = Field(
        default=None, description="本集原文的 Unicode 码点区间 [start,end)，可覆盖改写或浓缩的情节"
    )
    video_model: ShotModel | None = Field(default=None, description="供应商/模型，null 继承项目设置")
    video_resolution: str | None = None
    note: str | None = None


class StoryboardInput(ShotInput):
    scenes: list[str] = Field(default_factory=list, description="出场场景登记名")
    props: list[str] = Field(default_factory=list, description="出场道具登记名")
    image_prompt: PromptText | None = Field(
        default=None, description="首帧画面。" + MENTIONS + "同时在对应的出场列表中列出名称。"
    )
    video_prompt: PromptText | None = Field(
        default=None,
        description='首帧之后的动作、运镜与角色现场台词。纯动作描述直接书写，角色现场台词行内写 <say who="角色名">台词</say>。',
    )
    image_model: ShotModel | None = None
    image_resolution: str | None = None
    extra_reference_materials: list[str] | None = None


class NarrationSegmentInput(StoryboardInput):
    """旁白分镜。镜号由系统分配。"""

    segment_id: str | None = Field(default=None, description="可选批内临时编号")
    novel_text: str = Field(description="用于旁白配音的小说原文")
    characters_in_segment: list[str] = Field(description="出场角色登记名或角色名/造型名")
    utterances: list[CharacterLine] = Field(
        default_factory=list, description="按发声顺序排列的角色台词，旁白写在 novel_text"
    )


class DramaSceneInput(StoryboardInput):
    """剧情分镜。镜号由系统分配。"""

    scene_id: str | None = Field(default=None, description="可选批内临时编号")
    characters_in_scene: list[str] = Field(description="出场角色登记名或角色名/造型名")
    voiceover: str = Field(
        default="",
        description="后期叙述者旁白文案，供配音与字幕使用，无旁白填空字符串；不可与 video_prompt 中的 <say> 角色台词同时存在",
    )
    utterances: list[Utterance] = Field(
        default_factory=list,
        description="按实际发声顺序排列的历史发声兼容列表，新稿请在 video_prompt 用 <say> 或填写 voiceover",
    )
    source_text: str = Field(default="", description="原文摘录或浓缩情节，只用于追溯，可配合 source_anchor 定位")
    scene_description: str = Field(default="", description="视觉改编描述")


class AdShotInput(StoryboardInput):
    """广告分镜。"""

    shot_id: str | None = None
    section: str = Field(description="广告段落名，如 hook 或 demo")
    voiceover_text: str = Field(description="完整口播文案，无口播填空字符串")
    source_text: str = Field(default="", description="简报摘录")
    characters_in_shot: list[str] = Field(default_factory=list)
    products_in_shot: list[str] = Field(default_factory=list)
    utterances: list[CharacterLine] = Field(default_factory=list, description="按发声顺序排列的角色台词")


class ReferenceVideoUnitInput(ShotInput):
    """参考生视频单元。参考图与现场角色发声从正文解析，后期旁白存于 voiceover。"""

    unit_id: str | None = Field(default=None, description="可选批内临时编号")
    text: PromptText = Field(
        description="完整画面、动作与角色现场台词正文。"
        + MENTIONS
        + '角色现场台词写 <say who="角色名">台词</say>（画外音角色只写 <say> 不写 @[角色名]）。'
    )
    voiceover: str = Field(
        default="",
        description="后期叙述者旁白文案，供配音与字幕使用，无旁白填空字符串；不可与 text 中的 <say> 角色台词同时存在",
    )
    source_text: str = Field(default="", description="原文摘录或浓缩情节，只用于追溯")


AuthoringShot = NarrationSegmentInput | DramaSceneInput | AdShotInput | ReferenceVideoUnitInput


class ShotFields(TypedDict, total=False):
    """只提供要修改的字段，按目标镜头的模式校验。"""

    duration_seconds: Duration | None
    source_anchor: SourceAnchor | None
    source_text: str
    novel_text: str
    scene_description: str
    text: str
    voiceover: str
    utterances: list[Utterance]
    characters_in_scene: list[str]
    characters_in_segment: list[str]
    characters_in_shot: list[str]
    scenes: list[str]
    props: list[str]
    products_in_shot: list[str]
    section: str
    voiceover_text: str
    image_prompt: PromptText | None
    video_prompt: PromptText | None
    image_model: ShotModel | None
    video_model: ShotModel | None
    image_resolution: str | None
    video_resolution: str | None
    extra_reference_materials: list[str] | None
    note: str | None


class PatchAppendOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["append"]
    items: list[AuthoringShot] = Field(min_length=1, description="同一模式下按播放顺序追加的完整分镜。无稿时自动建稿。")


class PatchReplaceOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["replace"]
    items: list[AuthoringShot] = Field(description="覆盖整集分镜，空数组清空。须单独提交，所有镜头分配新号。")


class TextReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    old_text: str = Field(min_length=1, description="目标字符串字段当前内容中恰好出现一次的原片段")
    new_text: str = Field(description="替换后的新片段")


NonEmptyReplacementList = Annotated[list[TextReplacement], Field(min_length=1)]
FieldReplacements = Annotated[dict[str, NonEmptyReplacementList], Field(min_length=1)]


class PatchUpdateOperation[Fields = dict[str, Any]](BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["update"]
    id: str = Field(min_length=1, description="要修改的条目 id（segment_id / scene_id / shot_id / unit_id）")
    fields: Annotated[Fields, Field(min_length=1)] | None = Field(
        default=None,
        description="字段名到新值的映射。image_model、video_model 填供应商/模型，null 恢复继承。参考生视频仅支持 video_model",
    )
    replacements: FieldReplacements | None = Field(
        default=None,
        description="对字符串字段按 old_text 替换为 new_text，每条 old_text 须在当前字段值中恰好出现一次，不可与 fields 同时修改同一字段",
    )

    @model_validator(mode="after")
    def _validate_changes(self) -> PatchUpdateOperation[Fields]:
        has_fields = bool(self.fields)
        has_replacements = bool(self.replacements)
        if not has_fields and not has_replacements:
            raise ValueError("update requires non-empty fields or replacements")
        if self.replacements is not None:
            for key in self.replacements:
                if not key.strip():
                    raise ValueError("replacement field name must be non-empty")
        if isinstance(self.fields, Mapping) and self.replacements:
            overlap = set(self.fields).intersection(self.replacements)
            if overlap:
                joined = ", ".join(sorted(overlap))
                raise ValueError(f"fields and replacements cannot modify the same field: {joined}")
        return self


class PatchInsertOperation[Shot = dict[str, Any]](BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["insert", "insert_after"]
    after_id: str | None = Field(
        default=None,
        min_length=1,
        description="新条目插在这个 id 之后；省略或为 null 时插到最前（空脚本的第一条即如此）",
    )
    item: Shot = Field(
        description="新条目的完整内容；id 由系统分配，取本集用过的最大序号之后的号，已删除条目的编号不会再发出"
    )


class PatchRemoveOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["remove"]
    id: str = Field(min_length=1, description="要删除的条目 id")


class PatchMoveOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["move", "move_after"]
    id: str = Field(min_length=1, description="要移动的条目 id")
    after_id: str | None = Field(
        default=None,
        min_length=1,
        description="移到这个 id 之后；省略或为 null 时移到最前",
    )


class PatchSplitOperation[Shot = dict[str, Any]](BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["split"]
    id: str = Field(min_length=1, description="要拆分的条目 id；第一段沿用该 id，其余段按新增条目的规则分配新 id")
    parts: list[Shot] = Field(min_length=2, description="拆分后的各段完整内容，按顺序排列，至少两段")


class HistoryOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    op: Literal["undo", "restore"]
    revision: int = Field(ge=1, strict=True, description="撤销这一版的修改或恢复到这一版")
