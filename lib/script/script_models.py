"""正式脚本的数据模型与时长计算。"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import PydanticCustomError

_STRICT_CONFIG = ConfigDict(extra="forbid")


def _require_non_blank_prompt(value: str) -> str:
    """提示词不得为空白：空串等价于「没有提示词」，渲染层同样以 ValueError 拒绝。"""
    if not value.strip():
        raise ValueError("prompt text must not be empty")
    return value


PromptText = Annotated[str, AfterValidator(_require_non_blank_prompt)]

ShotModel = Annotated[str, Field(pattern=r"^[^/\s]+/[^\s]+$")]

PendingPrompt = SkipJsonSchema[None]

PENDING_AUTHORING_FIELD = "pending_authoring"


def is_pending_authoring(item: object) -> bool:
    """条目是否显式标记为待编写（缺省或为 false 均视为非待编写，兼容历史条目）。"""
    return isinstance(item, Mapping) and item.get(PENDING_AUTHORING_FIELD) is True


class GeneratedAssets(BaseModel):
    """生成资源状态（初始化为空）"""

    model_config = _STRICT_CONFIG

    storyboard_image: str | None = Field(default=None, description="分镜图路径")
    storyboard_last_image: str | None = Field(default=None, description="分镜图最后一帧路径")
    video_clip: str | None = Field(default=None, description="视频片段路径")
    video_thumbnail: str | None = Field(default=None, description="视频缩略图路径")
    video_uri: str | None = Field(default=None, description="视频 URI")
    narration_audio: str | None = Field(default=None, description="旁白配音路径")
    status: Literal["pending", "storyboard_ready", "completed"] = Field(default="pending", description="生成状态")
    video_generated_at: SkipJsonSchema[str | None] = Field(default=None, description="视频生成完成时间（ISO8601 UTC）")
    grid_id: SkipJsonSchema[str | None] = Field(default=None, description="历史宫格图 ID")
    grid_cell_index: SkipJsonSchema[int | None] = Field(default=None, description="历史宫格单元格索引")
    source_signature: SkipJsonSchema[str | None] = Field(default=None, description="历史产物来源签名")


def get_generated_assets(item: dict) -> dict:
    """归一化访问 item 的 ``generated_assets`` 容器。

    该字段来自磁盘上的剧本 JSON，不可信任：外部编辑可能把它损坏成非 dict（如
    list/字符串）。归一化为空 dict 而非抛错，让调用方走各自「该资产未生成」的
    既有分支（单条跳过 / 可读拒绝），不会在批量入队时因为一条脏数据抛未捕获
    ``AttributeError`` 中断整批。
    """
    assets = item.get("generated_assets")
    return assets if isinstance(assets, dict) else {}


UtteranceKind = Literal["dialogue", "voiceover"]


class Utterance(BaseModel):
    """分镜级有序发声条目：插入顺序即幕内时序（台词与画外音的先后）。

    判别式联合 ``{kind, speaker, text}``，``kind`` 决定下游路由与 ``kind ⇄ speaker`` 约束：
    - ``dialogue``：角色发声（对白、内心独白、角色画外解说），必带非空 ``speaker``，
      进视频 YAML 交供应商出口型音轨；
    - ``voiceover``：无说话人的旁白解说，``speaker`` 必为 ``None``，不作视频提示词（留给字幕 / TTS）。

    取显式 ``kind`` 而非「speaker 有无隐式判别」：与 ``ReferenceResource.type`` 既有判别式风格一致、
    LLM 结构化输出更稳（见 ADR 0008）。
    """

    model_config = _STRICT_CONFIG

    kind: UtteranceKind = Field(
        description="有角色归属的发声用 dialogue 并填写非空 speaker，无角色归属的叙述者旁白用 voiceover 且 speaker=null。"
    )
    speaker: str | None = Field(default=None, description="说话角色名；dialogue 必填非空，voiceover 必须为 null。")
    text: str = Field(description="发声内容原文，逐字保留")

    @model_validator(mode="before")
    @classmethod
    def _normalize_speaker(cls, data: object) -> object:
        if isinstance(data, dict):
            speaker = data.get("speaker")
            if isinstance(speaker, str) and not speaker.strip():
                data = {**data, "speaker": None}
        return data

    @model_validator(mode="after")
    def _check_kind_speaker(self) -> Utterance:
        if self.kind == "dialogue":
            if not self.speaker:
                raise PydanticCustomError(
                    "dialogue_speaker_required", "Value error, dialogue utterance 必须带非空 speaker"
                )
        elif self.speaker is not None:
            raise PydanticCustomError("voiceover_speaker_forbidden", "Value error, voiceover utterance 不得带 speaker")
        return self


class CharacterLine(BaseModel):
    """旁白与广告的画外音已有专用字段，列表只允许角色台词。"""

    model_config = _STRICT_CONFIG

    kind: Literal["dialogue"]
    speaker: str = Field(pattern=r"\S")
    text: str


class SourceAnchor(BaseModel):
    """规范化集原文的码点区间 [start, end)，[0, 0) 表示原文已删除。"""

    model_config = _STRICT_CONFIG
    start: int = Field(strict=True, ge=0)
    end: int = Field(strict=True, ge=0)

    @model_validator(mode="after")
    def check_range(self):
        if self.start >= self.end and (self.start or self.end):
            raise ValueError("invalid source range")
        return self


class NarrationSegment(BaseModel):
    """旁白/解说的分镜

    注意：不设独立 `episode` 字段。集号已经编码在 `segment_id`（格式 E{集}S{序号}）中，
    与 `DramaScene.scene_id` / `ReferenceVideoUnit.unit_id` 保持一致。避免 AI 在每个
    segment 上重复生成集号造成幻觉污染（详见 `NarrationEpisodeScript` docstring）。
    """

    model_config = _STRICT_CONFIG

    LEGACY_DROPPED_FIELDS: ClassVar[frozenset[str]] = frozenset({"clues_in_segment", "segment_break"})

    @model_validator(mode="before")
    @classmethod
    def _strip_legacy_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            for k in cls.LEGACY_DROPPED_FIELDS:
                data.pop(k, None)
        return data

    segment_id: str = Field(description="分镜 ID，格式 E{集}S{序号} 或 E{集}S{序号}_{子序号}")
    duration_seconds: int | None = Field(default=None, strict=True, gt=0, description="按语速和动作估算的秒数，可暂缺")
    utterances: list[CharacterLine] = Field(default_factory=list, description="按顺序出现的角色台词")
    source_anchor: SkipJsonSchema[SourceAnchor | None] = Field(default=None, exclude_if=lambda value: value is None)
    novel_text: str = Field(description="小说原文（必须原样保留，用于后期配音）")
    characters_in_segment: list[str] = Field(description="出场角色名称列表")
    scenes: list[str] = Field(default_factory=list, description="出场场景名称列表")
    props: list[str] = Field(default_factory=list, description="出场道具名称列表")
    image_model: SkipJsonSchema[ShotModel | None] = None
    video_model: SkipJsonSchema[ShotModel | None] = None
    image_resolution: SkipJsonSchema[str | None] = None
    video_resolution: SkipJsonSchema[str | None] = None
    extra_reference_materials: SkipJsonSchema[list[str] | None] = None
    image_prompt: PromptText | PendingPrompt = Field(default=None, description="分镜图生成提示词")
    video_prompt: PromptText | PendingPrompt = Field(default=None, description="视频生成提示词")
    note: SkipJsonSchema[str | None] = Field(default=None, description="用户备注（不参与生成）")
    end_frame_image: SkipJsonSchema[str | None] = Field(default=None, description="尾帧快照路径（项目内相对路径）")
    generated_assets: SkipJsonSchema[GeneratedAssets] = Field(
        default_factory=GeneratedAssets, description="生成资源状态"
    )
    needs_replan: SkipJsonSchema[bool] = Field(default=False, description="该单元需要人工重新规划")
    pending_authoring: SkipJsonSchema[bool] = Field(default=False, description="该条目待编写")


class NovelInfo(BaseModel):
    """小说来源信息

    title/chapter 都带 default,以便 SkipJsonSchema[NovelInfo] 的 default_factory=NovelInfo 构造。
    真实值由 ``ScriptGenerator._add_metadata`` setdefault 注入(项目 title + 分集账本标题,账本标题为空时留空);
    LLM 不再被引导填写,避免虚构章节名污染下游消费方。
    """

    model_config = _STRICT_CONFIG

    title: str = Field(default="", description="小说标题")
    chapter: str = Field(default="", description="章节名称")


class NarrationEpisodeScript(BaseModel):
    """旁白/解说剧本

    注意：`episode` 字段不在 schema 中。CLI 参数 `--episode N` 是集号的唯一真相源，
    由 `ScriptGenerator._add_metadata` 写入。不让 AI 生成该字段，避免幻觉写错集号
    进而污染 project.json（曾导致 episode_10.json 内部 episode=1 覆盖第 1 集条目）。

    顶层**不**走 ``extra="forbid"``:``episode`` / ``metadata`` 等字段由运行时注入
    (``_add_metadata`` / ``_write_script_unlocked``)而非 schema 内字段,顶层 forbid
    会让现有写盘流程崩;``generation_mode`` 不在其列——生成模式的真相源是 project.json,剧本
    不留戳,生成写盘前由 ``ScriptGenerator._add_metadata`` 剥离,存量在制品里的残留字段按
    未知字段忽略。typo 防护靠子模型(NarrationSegment 等)的 ``extra="forbid"`` 在嵌套字段路径上挡。
    """

    title: str = Field(description="剧集标题")
    content_mode: SkipJsonSchema[Literal["narration"]] = Field(default="narration", description="创作类型")
    novel: SkipJsonSchema[NovelInfo] = Field(default_factory=NovelInfo, description="小说来源信息")
    hook: SkipJsonSchema[str | None] = Field(default=None, description="集尾钩子（来自分集账本）")
    next_episode_teaser: SkipJsonSchema[str | None] = Field(default=None, description="下集预告语（来自分集账本）")
    segments: list[NarrationSegment] = Field(description="分镜列表")


class DramaScene(BaseModel):
    """剧情演绎的分镜。"""

    model_config = _STRICT_CONFIG

    LEGACY_DROPPED_FIELDS: ClassVar[frozenset[str]] = frozenset({"scene_type", "clues_in_scene", "segment_break"})

    @model_validator(mode="before")
    @classmethod
    def _strip_legacy_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if k not in cls.LEGACY_DROPPED_FIELDS}
        return data

    scene_id: str = Field(min_length=1, description="分镜 ID，格式 E{集}S{序号} 或 E{集}S{序号}_{子序号}")
    duration_seconds: int | None = Field(default=None, strict=True, gt=0, description="按语速和动作估算的秒数，可暂缺")
    characters_in_scene: list[str] = Field(description="出场角色名称列表")
    scenes: list[str] = Field(default_factory=list, description="出场场景名称列表")
    props: list[str] = Field(default_factory=list, description="出场道具名称列表")
    image_model: SkipJsonSchema[ShotModel | None] = None
    video_model: SkipJsonSchema[ShotModel | None] = None
    image_resolution: SkipJsonSchema[str | None] = None
    video_resolution: SkipJsonSchema[str | None] = None
    extra_reference_materials: SkipJsonSchema[list[str] | None] = None
    image_prompt: PromptText | PendingPrompt = Field(default=None, description="分镜图生成提示词")
    video_prompt: PromptText | PendingPrompt = Field(default=None, description="视频生成提示词")
    voiceover: str = Field(default="", description="后期叙述者旁白文案，不进入视频生成提示词")
    utterances: list[Utterance] = Field(
        default_factory=list,
        description="历史分镜级有序发声序列兼容字段",
    )
    source_anchor: SkipJsonSchema[SourceAnchor | None] = Field(default=None, exclude_if=lambda value: value is None)
    source_text: str = Field(default="", description="原文摘录或浓缩情节，用于追溯，不朗读")
    scene_description: SkipJsonSchema[str] = Field(default="", description="视觉改编描述")
    note: SkipJsonSchema[str | None] = Field(default=None, description="用户备注（不参与生成）")
    end_frame_image: SkipJsonSchema[str | None] = Field(default=None, description="尾帧快照路径（项目内相对路径）")
    generated_assets: SkipJsonSchema[GeneratedAssets] = Field(
        default_factory=GeneratedAssets, description="生成资源状态"
    )
    needs_replan: SkipJsonSchema[bool] = Field(default=False, description="该单元需要人工重新规划")
    pending_authoring: SkipJsonSchema[bool] = Field(default=False, description="该条目待编写")


class DramaEpisodeScript(BaseModel):
    """剧情演绎剧本

    注意：`episode` 字段不在 schema 中，集号由 CLI 真相源通过 `_add_metadata` 写入。
    详见 `NarrationEpisodeScript` docstring。顶层不走 ``extra="forbid"`` 同理。
    """

    title: str = Field(description="剧集标题")
    content_mode: SkipJsonSchema[Literal["drama"]] = Field(default="drama", description="创作类型")
    novel: SkipJsonSchema[NovelInfo] = Field(default_factory=NovelInfo, description="小说来源信息")
    hook: SkipJsonSchema[str | None] = Field(default=None, description="集尾钩子（来自分集账本）")
    next_episode_teaser: SkipJsonSchema[str | None] = Field(default=None, description="下集预告语（来自分集账本）")
    scenes: list[DramaScene] = Field(description="分镜列表")


class AdShot(BaseModel):
    """广告/短片的分镜——平铺 shots[] 的最小单元。

    ``section`` 是带货框架段落标签（hook/pain_point/product_reveal/selling_point/
    demo/trust/price_promo/cta 八值引导，不硬枚举，留给 prompt 资产约束）；
    ``voiceover_text`` 是一等口播文案，字幕导出与后续 TTS 的单一来源。商品按名字
    引用 ``products_in_shot``（对应 project.json 的 products bucket），氛围分镜该列表为空。
    """

    model_config = _STRICT_CONFIG

    @model_validator(mode="before")
    @classmethod
    def _fill_pending_prompts(cls, data: object) -> object:
        """待编写分镜可以不带提示词字段：补成 null，其余分镜仍须两侧齐备。"""
        if isinstance(data, dict) and data.get("pending_authoring") is True:
            data = {"image_prompt": None, "video_prompt": None, **data}
        return data

    shot_id: str = Field(description="分镜 ID，格式 E{集}S{序号} 或 E{集}S{序号}_{子序号}")
    section: str = Field(
        description="带货框架段落标签（如 hook/pain_point/product_reveal/selling_point/demo/trust/price_promo/cta）"
    )
    duration_seconds: int | None = Field(default=None, strict=True, gt=0, description="按语速和动作估算的秒数，可暂缺")
    utterances: list[CharacterLine] = Field(default_factory=list, description="按顺序出现的角色台词")
    voiceover_text: str = Field(description="口播文案（必须完整可照稿配音，可为空字符串）")
    source_anchor: SkipJsonSchema[SourceAnchor | None] = Field(default=None, exclude_if=lambda value: value is None)
    source_text: str = Field(default="", description="简报原文摘录，不参与发声")
    characters_in_shot: list[str] = Field(default_factory=list, description="出场角色名称列表")
    scenes: list[str] = Field(default_factory=list, description="出场场景名称列表")
    props: list[str] = Field(default_factory=list, description="出场道具名称列表")
    products_in_shot: list[str] = Field(default_factory=list, description="出场商品名称列表，非空即商品分镜")
    image_model: SkipJsonSchema[ShotModel | None] = None
    video_model: SkipJsonSchema[ShotModel | None] = None
    image_resolution: SkipJsonSchema[str | None] = None
    video_resolution: SkipJsonSchema[str | None] = None
    extra_reference_materials: SkipJsonSchema[list[str] | None] = None
    image_prompt: PromptText | PendingPrompt = Field(description="分镜图生成提示词")
    video_prompt: PromptText | PendingPrompt = Field(description="视频生成提示词")
    note: SkipJsonSchema[str | None] = Field(default=None, description="用户备注（不参与生成）")
    end_frame_image: SkipJsonSchema[str | None] = Field(default=None, description="尾帧快照路径（项目内相对路径）")
    generated_assets: SkipJsonSchema[GeneratedAssets] = Field(
        default_factory=GeneratedAssets, description="生成资源状态"
    )
    needs_replan: SkipJsonSchema[bool] = Field(default=False, description="该单元需要人工重新规划")
    pending_authoring: SkipJsonSchema[bool] = Field(default=False, description="该条目待编写")


class AdEpisodeScript(BaseModel):
    """广告/短片剧本（恒单集，剧本即第 1 集脚本文件）。

    注意：`episode` 字段不在 schema 中，集号由 CLI 真相源通过 `_add_metadata` 写入。
    详见 `NarrationEpisodeScript` docstring。顶层不走 ``extra="forbid"`` 同理。
    """

    title: str = Field(description="短片标题")
    content_mode: SkipJsonSchema[Literal["ad"]] = Field(default="ad", description="创作类型")
    novel: SkipJsonSchema[NovelInfo] = Field(default_factory=NovelInfo, description="小说来源信息")
    shots: list[AdShot] = Field(description="分镜列表")


REFERENCE_UNIT_DURATION_RANGE: tuple[int, int] = (1, 300)

AD_TARGET_DURATION_DRIFT_THRESHOLD = 0.20


def ad_shot_duration_seconds(shot: object) -> int:
    """ad 单个分镜时长（秒）的脏数据归一口径：非 dict 条目、非正整数时长
    （bool 按 int 子类排除）一律按 0 计、不抛。

    分镜图生视频的总时长偏差观察经 ``ad_script_total_duration`` 共用此口径。
    """
    if not isinstance(shot, dict):
        return 0
    value = shot.get("duration_seconds")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def ad_script_total_duration(shots: object) -> int:
    """ad 剧本 shots 总时长（秒）。

    与 target_duration 偏差观察的求和口径单一真相源（``ScriptGenerator`` 探针与
    ``DataValidator`` 共用）：脏数据按 0 计、不抛（见 ``ad_shot_duration_seconds``）——
    求和服务于"仅 warn"的轻量观察与 metadata 统计，对降级保存的原始 dict 也要稳健。
    """
    if not isinstance(shots, list):
        return 0
    return sum(ad_shot_duration_seconds(shot) for shot in shots)


_ITEM_FALLBACK_DURATIONS: dict[str, int] = {"segments": 4, "scenes": 8, "shots": 0, "video_units": 0}


def item_duration(kind: str, item: object) -> int:
    """单条剧本条目时长（秒）的脏数据归一口径——沿 ``ad_shot_duration_seconds`` 先例推广到四骨架。

    非 dict 条目无时长语义按 0 计；dict 内 ``duration_seconds`` 缺失，或为脏值
    （None / 布尔 / 非正整数 / 浮点 / 字符串）一律回退按 ``kind`` 查 ``_ITEM_FALLBACK_DURATIONS``
    的兜底时长。只认真正的正整数（bool 按 int 子类排除），与校验器「``duration <= 0`` 判无效」一致。
    """
    if not isinstance(item, dict):
        return 0
    value = item.get("duration_seconds")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return _ITEM_FALLBACK_DURATIONS[kind]


def script_duration_total(kind: str, items: object) -> int:
    """按骨架种类求剧本条目总时长（秒）——脏数据稳健、不抛（见 ``item_duration``）。

    ``items`` 非 list（含 null 这类降级保存的脏值）按空处理返回 0。读时计算与写盘重算
    共用此单一真相源，避免三处各自维护同一兜底表与守卫。
    """
    if not isinstance(items, list):
        return 0
    return sum(item_duration(kind, item) for item in items)


class ReferenceResource(BaseModel):
    """参考图引用——只存名称 + 类型，具体路径从 project.json 对应 bucket 读时解析。

    执行期派生物，不落盘：视频单元只持久化正文，参考图由正文的 ``@[名称]`` 在渲染与请求
    投影时解析（见 :func:`lib.script.reference_video.text_parser.derive_references_from_text`）。
    """

    model_config = _STRICT_CONFIG

    type: Literal["product", "character", "scene", "prop"] = Field(description="引用的资源类型")
    name: str = Field(description="商品/角色/场景/道具名称，必须在 project.json 对应 bucket 中已注册")


@dataclass(frozen=True)
class ResolvedReferenceAsset:
    """一个逻辑引用展开出的图片候选；可用性由注入的资产适配器判断。"""

    path: Path
    reference: ReferenceResource
    kind: str = "asset"


class ReferenceVideoUnit(BaseModel):
    """视频单元——一个视频文件的最小生成粒度。

    ``text`` 是这个单元的唯一持久化内容真相：一段自由书写的正文，参考图与发声归属都从它
    读时或执行期派生，不另存结构。unit 是一次生成调用的单元，一个 unit 一个
    编排时长：``duration_seconds`` 是剧本时长的唯一真相，执行前预检再把它投影到供应商申请档位。
    """

    model_config = _STRICT_CONFIG

    video_model: SkipJsonSchema[ShotModel | None] = None
    image_resolution: SkipJsonSchema[str | None] = None
    video_resolution: SkipJsonSchema[str | None] = None
    extra_reference_materials: SkipJsonSchema[list[str] | None] = None
    unit_id: str = Field(description="格式 E{集}U{序号}")
    text: str = Field(
        description='单元画面与角色现场台词正文，出镜引用写 @[名称]，角色现场台词写 <say who="角色">台词</say>'
    )
    voiceover: str = Field(default="", description="后期叙述者旁白文案，不进入视频生成提示词")
    duration_seconds: int | None = Field(default=None, strict=True, ge=0, description="按语速和动作估算的秒数，可暂缺")
    note: SkipJsonSchema[str | None] = Field(default=None, description="用户备注")
    generated_assets: SkipJsonSchema[GeneratedAssets] = Field(
        default_factory=GeneratedAssets, description="生成资源状态"
    )
    needs_replan: SkipJsonSchema[bool] = Field(default=False, description="该单元需要人工重新规划")
    source_anchor: SkipJsonSchema[SourceAnchor | None] = Field(default=None, exclude_if=lambda value: value is None)
    source_text: SkipJsonSchema[str] = Field(default="", description="该单元所依据的原文摘录或浓缩情节")
    pending_authoring: SkipJsonSchema[bool] = Field(default=False, description="该条目待编写")

    @model_validator(mode="after")
    def _validate_replan_shell(self) -> ReferenceVideoUnit:
        """保留旧迁移空壳的零秒标记。撰稿时未知时长留空。"""
        if self.duration_seconds == 0 and (self.text.strip() or self.voiceover.strip() or not self.needs_replan):
            raise ValueError("duration must be positive or null")
        if self.extra_reference_materials:
            raise ValueError("extra_reference_materials is not supported for reference video units")
        return self


class ReferenceVideoScript(BaseModel):
    """参考生视频剧集脚本。

    注意：`episode` 字段不在 schema 中，集号由 CLI 真相源通过 `_add_metadata` 写入。
    详见 `NarrationEpisodeScript` docstring。顶层不走 ``extra="forbid"`` 同理。

    ``content_mode`` 仅承担"内容类型"维度（narration/drama/ad）；"视频来源"维度是项目级事实
    （``project.json`` 的 ``generation_mode``），剧本不携带——生成模式创建时锁定，剧本骨架种类
    本身即生成模式的体现。
    """

    title: str = Field(description="剧集标题")
    content_mode: SkipJsonSchema[Literal["narration", "drama", "ad"]] = Field(
        default="narration", description="内容类型（narration/drama/ad）"
    )
    novel: SkipJsonSchema[NovelInfo] = Field(default_factory=NovelInfo, description="小说来源信息")
    hook: SkipJsonSchema[str | None] = Field(default=None, description="集尾钩子（来自分集账本）")
    next_episode_teaser: SkipJsonSchema[str | None] = Field(default=None, description="下集预告语（来自分集账本）")
    video_units: list[ReferenceVideoUnit] = Field(description="视频单元列表")


def resolve_content_mode(script: dict[str, Any], project: dict[str, Any]) -> str:
    """剧本级 ``content_mode`` 缺失（存量 episode 未打戳）时回退到项目级配置，与
    ``lib.project.data_validator._validate_episode_payload`` 已校验通过的既定口径一致——存量
    episode 允许省略该字段、由项目值兜底，读侧（生成任务）不能另起一份更严格的判定。
    """
    return script.get("content_mode", project.get("content_mode", "narration"))
