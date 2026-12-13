"""按窗口请求文本模型提出切分点，校验后在项目锁内追加新集。"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import (
    StructuredOutputExhaustedError,
    TextGenerationRequest,
    TextOutputTruncatedError,
    TextTaskType,
    summarize_validation_error,
)
from lib.backends.text_generator import TextGenerator
from lib.episode.episode_excerpts import edge_sentences
from lib.episode.episode_source_commands import EpisodeSourceError, cut_episodes, remainder
from lib.episode.episode_sources import discover_sources, remaining_sources
from lib.episode.episode_target_volume import resolve_episode_target_volume
from lib.episode.source_kinds import DEFAULT_SOURCE_KIND, whole_source_file_kind
from lib.episode.source_text import normalize_source_text
from lib.infra.async_thread import run_noninterruptible_sync
from lib.infra.text_metrics import count_reading_units, reading_unit_noun
from lib.infra.text_utils import strip_json_code_fences
from lib.project.project_manager import ProjectManager
from lib.project.source_language import project_source_language
from lib.prompts.prompt_templates.builtin import builtin_templates

EPISODE_PLANNING_SLOT = "episode-planning"
EPISODE_PLANNING_NEXT_SLOT = "episode-planning-next"
EPISODE_PLANNING_SLOTS = (EPISODE_PLANNING_SLOT, EPISODE_PLANNING_NEXT_SLOT)

logger = logging.getLogger(__name__)

PLANNING_WINDOW_CHARS = 50000

_EPISODE_OUTPUT_TOKENS = {"drama": 500, "narration": 200}

_OUTPUT_SAFETY_FACTOR = 0.5

_MAX_PLAN_ATTEMPTS = 3

_CONTEXT_EPISODES_LIMIT = 5

_MISSING_RANGE_LISTED_LIMIT = 10


class EpisodePlanningError(RuntimeError):
    """分集规划失败（源文缺失、校验重试耗尽等）。"""


class PlanningConflictError(EpisodePlanningError):
    """规划期间账本被并发修改，提交被拒绝；重新调用即可基于新状态规划。"""


class NoCutPointError(EpisodePlanningError):
    """窗口内找不到剧情弧完整的切分点。``source_file`` / ``offset`` 是这一批未切分原文的起点。"""

    def __init__(self, *, source_file: str, offset: int):
        self.source_file = source_file
        self.offset = offset
        super().__init__(
            f"{source_file} 从偏移 {offset} 起的这一段原文里找不到剧情弧完整的切分点；"
            "可以先手工切出这一段，再从切分处继续规划。"
        )


class PlanningOutputTruncatedError(EpisodePlanningError, TextOutputTruncatedError):
    """分集规划中文本模型的输出被截断：同时是规划失败与 :class:`TextOutputTruncatedError`，字段沿用后者。"""

    def __init__(self, cause: TextOutputTruncatedError):
        TextOutputTruncatedError.__init__(
            self,
            provider=cause.provider,
            model=cause.model,
            output_tokens=cause.output_tokens,
            provider_id=cause.provider_id,
            custom_model=cause.custom_model,
        )


def episodes_per_batch(max_output_tokens: int, content_mode: str) -> int:
    """每批最多规划的集数 = 规划预算 × 安全系数 ÷ 每集输出估算，至少 1 集。"""
    estimate = _EPISODE_OUTPUT_TOKENS["drama" if content_mode == "drama" else "narration"]
    return max(1, int(max_output_tokens * _OUTPUT_SAFETY_FACTOR) // estimate)


@dataclass
class EpisodePlanSummary:
    """单集摘要：标题 + 钩子 + 体量（按 source_language 计的阅读单位）+ 本集原文首句与尾句。"""

    episode: int
    title: str
    hook: str
    reading_units: int
    first_sentence: str
    last_sentence: str


@dataclass
class PlanResult:
    episodes: list[EpisodePlanSummary]
    cursor: dict[str, Any] | None
    source_exhausted: bool = False
    total_planned: int = 0


@dataclass
class _PlanningProgress:
    """本批规划时的全局进度快照，仅在 instructions 非空时注入 prompt（供模型换算切分节奏）。"""

    planned_count: int
    remaining_units: int
    window_units: int


@dataclass(frozen=True)
class _Window:
    """本批要读的源文：一个文件里从 ``start`` 到 ``limit`` 的原文，窗口从 ``start`` 起取。"""

    source_rel: str
    text: str
    start: int
    limit: int
    reaches_end: bool
    followed_by_episode: bool = False

    def end(self, window_chars: int) -> int:
        return self.limit if self.limit - self.start <= window_chars * 1.2 else self.start + window_chars

    def is_final(self, window_chars: int) -> bool:
        return self.end(window_chars) >= self.limit


_DRAFT_CONFIG = ConfigDict(extra="forbid")


class NarrationEpisodeDraft(BaseModel):
    """narration 条目：精确切分锚点 + 钩子。"""

    model_config = _DRAFT_CONFIG

    title: str = Field(min_length=1)
    hook: str = Field(min_length=1)
    end_anchor: str = Field(min_length=2)


class DramaEpisodeDraft(NarrationEpisodeDraft):
    """drama 条目加厚为分集大纲：故事节点 + 下集预告语。"""

    story_beats: list[str] = Field(min_length=1)
    next_episode_teaser: str | None = None


class NarrationPlanDraft(BaseModel):
    """空列表表示窗口内找不到剧情弧完整的切分点。"""

    model_config = _DRAFT_CONFIG

    episodes: list[NarrationEpisodeDraft]


class DramaPlanDraft(BaseModel):
    """空列表表示窗口内找不到剧情弧完整的切分点。"""

    model_config = _DRAFT_CONFIG

    episodes: list[DramaEpisodeDraft]


class _DraftRejected(Exception):
    """单轮 LLM 输出被 schema / 机械校验拒绝；reasons 注入下一轮重试 prompt。"""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


_PUNCT_FOLD: dict[str, str] = {
    "。": ".",
    "．": ".",
    "，": ",",
    "！": "!",
    "？": "?",
    "：": ":",
    "；": ";",
    "（": "(",
    "）": ")",
    "～": "~",
    "〜": "~",
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "＂": '"',
    "＇": "'",
}
assert all(len(dst) == 1 for dst in _PUNCT_FOLD.values()), "折叠表的值必须是单字符以保证等长映射"


def _fold_for_match(text: str) -> str:
    """构造匹配用折叠副本：折叠全/半角标点 + 把每个空白字符折成一个半角空格（逐字符等长，不合并连续空白）。

    严格逐字符 1:1 映射（每个字符映射为恰好一个字符，连续空白按原数量逐个保留、不压缩），
    长度与原文一致，因而折叠串上的偏移即原文 NFC 坐标系内的精确偏移。容差只限定在标点
    全/半角与单个空白字符的宽度，不做编辑距离 / 语义级模糊匹配。
    """
    out: list[str] = []
    for ch in text:
        folded = _PUNCT_FOLD.get(ch)
        if folded is not None:
            out.append(folded)
        elif ch.isspace():
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _find_all_overlapping(haystack: str, needle: str) -> list[int]:
    """收集 needle 在 haystack 内的全部起点（允许重叠）。

    str.count 只统计非重叠匹配，会把重叠出现（如 "aaaa" 中的 "aaa"）误判为唯一；
    步进 1 滑动查找，按允许重叠的口径判定 0/1/多次。空 needle 直接返回空列表
    （调用方的 anchor 受 min_length=2 约束不会为空，此处仅作 helper 的防御边界）。
    """
    if not needle:
        return []
    starts: list[int] = []
    found = haystack.find(needle)
    while found != -1:
        starts.append(found)
        found = haystack.find(needle, found + 1)
    return starts


def _resolve_boundaries(
    window: str,
    drafts: list[NarrationEpisodeDraft],
    *,
    snap_whitespace_tail: bool,
) -> list[int]:
    """把每集 end_anchor 解析为窗口内相对结束偏移，校验存在/唯一/连续。

    范围由锚点构造性保证连续不重叠：第 i 集 = [第 i-1 集末尾, 第 i 集锚点末尾)。
    末尾只剩空白时（``snap_whitespace_tail=True``，即 plan 命中全文结尾窗口）把
    最后一集贴齐到窗口末尾，贴齐后每个字符都归属某一集。

    锚点定位分级：先精确 ``find``（命中即与逐字节匹配完全一致，Tier1 不做任何归一）；
    精确落空时退化到容错——先对锚副本施加与 window 相同的 ``normalize_source_text`` 归一
    （NFC + 换行统一），把「window 已归一、anchor 未归一」整类失配一次性闭合，再按折叠
    全/半角标点 + 折叠空白宽度的等价口径在折叠副本上扫描。折叠对 window 为 1:1 等长映射，
    故命中起点即归一坐标系下的精确起点；跨度取归一后的锚长（``normalize_source_text`` 非
    长度保持，end 必须用归一锚长而非原 anchor 长，否则 \\r 或组合字符撑长会让偏移漂移）。
    切片仍取归一后的原文、不改写源文标点。折叠后仍多处命中时维持「无法唯一定位」拒绝。
    """
    reasons: list[str] = []
    ends: list[int] = []
    pos = 0
    ordering_valid = True
    folded_window: str | None = None
    for idx, ep in enumerate(drafts, start=1):
        anchor = ep.end_anchor
        match_len = len(anchor)
        starts = _find_all_overlapping(window, anchor)
        matched_by_fold = False
        if not starts:
            if folded_window is None:
                folded_window = _fold_for_match(window)
            normalized_anchor = normalize_source_text(anchor)
            starts = _find_all_overlapping(folded_window, _fold_for_match(normalized_anchor))
            if starts:
                matched_by_fold = True
                match_len = len(normalized_anchor)
        if not starts:
            reasons.append(f"第 {idx} 条的 end_anchor 在原文窗口中不存在（必须逐字摘抄，含标点）: {anchor!r}")
            ordering_valid = False
            continue
        if len(starts) > 1:
            if matched_by_fold:
                reasons.append(
                    f"第 {idx} 条的 end_anchor 在原文窗口中按归一（NFC 与换行统一）及标点全/半角、空白折叠对齐后出现 {len(starts)} 次"
                    f"（逐字精确匹配可能为 0 次），无法唯一定位，请改用更长或更独特、与原文逐字一致的片段: {anchor!r}"
                )
            else:
                reasons.append(
                    f"第 {idx} 条的 end_anchor 在原文窗口中出现 {len(starts)} 次，无法唯一定位，"
                    f"请改用更长或更独特的片段: {anchor!r}"
                )
            ordering_valid = False
            continue
        end = starts[0] + match_len
        if ordering_valid and end <= pos:
            reasons.append(
                f"第 {idx} 条的 end_anchor 位置不在上一集结尾之后（各集范围必须连续推进、不重叠）: {anchor!r}"
            )
            ordering_valid = False
            continue
        ends.append(end)
        pos = end
    if reasons:
        raise _DraftRejected(reasons)
    if snap_whitespace_tail and ends[-1] < len(window) and not window[ends[-1] :].strip():
        ends[-1] = len(window)
    return ends


class EpisodePlanner:
    """分集规划器。``generator`` 为 None 时仅可构造，调用 plan() 会报错。

    ``window_chars`` 只供测试缩小窗口，生产调用一律取 :data:`PLANNING_WINDOW_CHARS`。
    """

    def __init__(
        self,
        project_path: str | Path,
        generator: TextGenerator | None = None,
        *,
        max_attempts: int = _MAX_PLAN_ATTEMPTS,
        window_chars: int = PLANNING_WINDOW_CHARS,
    ):
        self.project_path = Path(project_path)
        self.project_name = self.project_path.name
        self.generator = generator
        self.max_attempts = max_attempts
        self.window_chars = window_chars
        self.pm = ProjectManager.for_project_dir(self.project_path)

    @classmethod
    async def create(cls, project_path: str | Path) -> EpisodePlanner:
        """异步工厂：按项目配置创建文本后端（与剧本生成同一条 SCRIPT 任务配置链）。"""
        project_name = Path(project_path).name
        generator = await TextGenerator.create(TextTaskType.SCRIPT, project_name, purpose=CallPurpose.EPISODE_PLANNING)
        return await asyncio.to_thread(cls, project_path, generator)

    async def plan(
        self,
        instructions: str | None = None,
        *,
        on_more_to_plan: Callable[[], Awaitable[None]] | None = None,
    ) -> PlanResult:
        def snapshot():
            with self.pm.locked_source_mutation(self.project_name):
                project = self.pm.load_project(self.project_name)
                docs = discover_sources(self.project_path, project)
                return project, remainder(project, docs), remaining_sources(project, docs)

        project, current, remaining = await asyncio.to_thread(snapshot)
        entries = project.get("episodes") or []
        if not current:
            return PlanResult([], project.get("split_position"), True, len(entries))
        language = project_source_language(project)
        window = _Window(current.source_file, current.text, 0, len(current.text), len(remaining) == 1)
        drafts, ends = await self._draft_window(
            project,
            window,
            context_entries=entries[-_CONTEXT_EPISODES_LIMIT:],
            instructions=(instructions or "").strip() or None,
            planned_count=len(entries),
            later_units=sum(count_reading_units(doc.text, language) for doc in remaining[1:]) if instructions else 0,
            on_more_to_plan=on_more_to_plan,
        )
        cuts = []
        for draft, end in zip(drafts, ends, strict=True):
            metadata: dict[str, Any] = {"title": draft.title, "hook": draft.hook}
            if isinstance(draft, DramaEpisodeDraft):
                metadata["outline"] = {
                    "story_beats": draft.story_beats,
                    "next_episode_teaser": draft.next_episode_teaser,
                }
            cuts.append((end, metadata))
        try:
            ids, cursor, exhausted, total = await run_noninterruptible_sync(
                cut_episodes, self.pm, self.project_name, current.revision, cuts
            )
        except EpisodeSourceError as exc:
            raise PlanningConflictError("分集进度已被并发修改或原文不可写，请重新读取。") from exc
        summaries = []
        start = 0
        for number, draft, end in zip(ids, drafts, ends, strict=True):
            segment = current.text[start:end]
            summaries.append(
                EpisodePlanSummary(
                    number, draft.title, draft.hook, count_reading_units(segment, language), *edge_sentences(segment)
                )
            )
            start = end
        return PlanResult(summaries, cursor, exhausted, total)

    async def _draft_window(
        self,
        project: Mapping[str, Any],
        window: _Window,
        *,
        context_entries: list[dict[str, Any]],
        instructions: str | None,
        planned_count: int,
        later_units: int,
        on_more_to_plan: Callable[[], Awaitable[None]] | None,
    ) -> tuple[list[NarrationEpisodeDraft], list[int]]:
        """取窗口、请求模型并校验，返回本批的集草稿与各集在窗口内的结尾偏移。

        窗口内找不到剧情弧完整的切分点时抛 :class:`NoCutPointError`。``on_more_to_plan`` 的调用时机见 :meth:`plan`。
        """
        if self.generator is None:
            raise RuntimeError("TextGenerator 未初始化，请使用 EpisodePlanner.create() 工厂方法")
        content_mode = "drama" if project.get("content_mode") == "drama" else "narration"
        max_episodes = episodes_per_batch(self.generator.planning_output_budget, content_mode)
        window_end = window.end(self.window_chars)
        window_text = window.text[window.start : window_end]
        window_is_final = window_end >= window.limit
        window_reaches_end = window_is_final and window.reaches_end
        if on_more_to_plan is not None and not window_reaches_end:
            await on_more_to_plan()
        draft_model: type[NarrationPlanDraft | DramaPlanDraft] = (
            DramaPlanDraft if content_mode == "drama" else NarrationPlanDraft
        )
        language = project_source_language(project)
        progress: _PlanningProgress | None = None
        if instructions:
            progress = _PlanningProgress(
                planned_count=planned_count,
                remaining_units=count_reading_units(window.text[window.start : window.limit], language) + later_units,
                window_units=count_reading_units(window_text, language),
            )

        source_kind = whole_source_file_kind(project, window.source_rel) or DEFAULT_SOURCE_KIND

        def _prompt(max_episodes: int, failure: list[str] | None) -> str:
            return _build_planning_prompt(
                project=project,
                source_kind=source_kind,
                window=window_text,
                window_is_final=window_is_final,
                followed_by_episode=window.followed_by_episode and window_is_final,
                max_episodes=max_episodes,
                content_mode=content_mode,
                context_entries=context_entries,
                instructions=instructions,
                progress=progress,
                failure=failure,
            )

        drafts, ends = await self._request_validated_drafts(
            draft_model,
            _prompt,
            window_text,
            snap_whitespace_tail=window_is_final,
            max_episodes=max_episodes,
        )
        if not drafts:
            raise NoCutPointError(source_file=window.source_rel, offset=window.start)
        if on_more_to_plan is not None and window_reaches_end and window_text[ends[-1] :].strip():
            await on_more_to_plan()
        return drafts, ends

    async def _request_validated_drafts(
        self,
        draft_model: type[NarrationPlanDraft | DramaPlanDraft],
        prompt_builder: Callable[[int, list[str] | None], str],
        window: str,
        *,
        snap_whitespace_tail: bool,
        max_episodes: int,
    ) -> tuple[list[NarrationEpisodeDraft], list[int]]:
        """LLM 调用 + schema/机械校验循环；重试 prompt 附上一轮失败原因。模型返回空列表时原样返回。

        同一窗口首次截断时可将目标集数折半一次，仍受本窗口尝试次数限制。

        后端结构化输出降级链耗尽的 :class:`StructuredOutputExhaustedError` 同样短路本循环，
        转为 :class:`EpisodePlanningError`，让 Agent 拿到「供应商结构化输出能力不足」的可读
        话术而非后端内部异常原文。
        """
        if self.generator is None:
            raise RuntimeError("TextGenerator 未初始化，请使用 EpisodePlanner.create() 工厂方法")
        failure: list[str] | None = None
        halved = False
        for attempt in range(1, self.max_attempts + 1):
            try:
                result = await self.generator.generate(
                    TextGenerationRequest(
                        prompt=prompt_builder(max_episodes, failure),
                        response_schema=draft_model,
                    ),
                    project_name=self.project_name,
                )
            except TextOutputTruncatedError as exc:
                if halved or max_episodes == 1 or attempt == self.max_attempts:
                    raise PlanningOutputTruncatedError(exc) from exc
                max_episodes //= 2
                halved = True
                failure = None
                continue
            except StructuredOutputExhaustedError as exc:
                raise EpisodePlanningError(str(exc)) from exc
            try:
                draft = self._parse_draft(result.text, draft_model)
                drafts: list[NarrationEpisodeDraft] = list(draft.episodes)
                if not drafts:
                    return [], []
                if len(drafts) > max_episodes:
                    logger.warning(
                        "规划输出 %d 集超过每批上限 %d，截断保留前 %d 集（其余留给下一批）",
                        len(drafts),
                        max_episodes,
                        max_episodes,
                    )
                    drafts = drafts[:max_episodes]
                ends = _resolve_boundaries(window, drafts, snap_whitespace_tail=snap_whitespace_tail)
                return drafts, ends
            except _DraftRejected as exc:
                failure = exc.reasons
                logger.warning("分集规划第 %d/%d 次尝试未通过校验", attempt, self.max_attempts)
        raise EpisodePlanningError(
            f"分集规划连续 {self.max_attempts} 次未通过校验，最后一轮原因：{'; '.join(failure or [])}"
        )

    @staticmethod
    def _parse_draft(
        response_text: str, draft_model: type[NarrationPlanDraft | DramaPlanDraft]
    ) -> NarrationPlanDraft | DramaPlanDraft:
        text = strip_json_code_fences(response_text)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("分集规划 JSON 无效 field=<root> response_chars=%d", len(response_text))
            raise _DraftRejected([f"输出不是合法 JSON：{exc}"]) from exc
        try:
            return draft_model.model_validate(data)
        except ValidationError as exc:
            issues = summarize_validation_error(exc, model=draft_model)
            logger.warning("分集规划 schema 校验失败 fields=%s response_chars=%d", issues, len(response_text))
            raise _DraftRejected([f"输出不符合 schema：{issues}"]) from exc


def _build_planning_prompt(
    *,
    project: Mapping[str, Any],
    source_kind: str,
    window: str,
    window_is_final: bool,
    max_episodes: int | None,
    followed_by_episode: bool = False,
    content_mode: str,
    context_entries: list[dict[str, Any]],
    instructions: str | None,
    failure: list[str] | None,
    progress: _PlanningProgress | None = None,
) -> str:
    """规划 prompt。仅面向文本模型，不做 i18n。

    ``instructions`` 为空时不注入附加指令分节，prompt 与无附加指令时逐字一致。``progress``
    非 None 时注入「全局进度」分节（调用方只在 instructions 非空时传入）。
    """
    overview = project.get("overview")
    if not isinstance(overview, Mapping):
        overview = {}
    language = project_source_language(project)
    target_volume = resolve_episode_target_volume(project, language=language)
    return builtin_templates.render(
        "text/episode_plan",
        content_mode=content_mode,
        source_kind=source_kind,
        synopsis=overview.get("synopsis") or None,
        genre=overview.get("genre") or None,
        target_language=language,
        unit_noun=reading_unit_noun(language),
        target_volume=None
        if target_volume is None
        else {
            "units": target_volume.units,
            "seconds": target_volume.seconds,
            "units_per_second": None
            if target_volume.units_per_second is None
            else f"{target_volume.units_per_second:g}",
        },
        max_episodes=max_episodes,
        context_entries=[
            {"episode": entry.get("episode"), "title": entry.get("title") or None, "hook": entry.get("hook") or ""}
            for entry in context_entries
        ],
        instructions=instructions or None,
        progress=None if progress is None else asdict(progress),
        window_is_final=window_is_final,
        followed_by_episode=followed_by_episode,
        failure=failure or None,
        window=window,
    )
