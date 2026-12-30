from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lib.project.asset_types import BUCKET_KEY, asset_name_comparison_key, normalize_asset_bucket
from lib.prompts.prompt_style import PRODUCT_FIDELITY, VIDEO_AVOID, audio_reference_instruction, media_style_lines
from lib.references.reference_catalog import ReferenceCatalog, build_reference_catalog, split_derivative_reference
from lib.script.reference_video.script_preview import (
    WARN_UNREGISTERED_MENTION,
    derive_utterances,
    derive_voice_bindings,
)
from lib.script.reference_video.text_parser import (
    extract_mentions,
    render_mentions_as_subjects,
    resolve_references,
    split_prompt_lines,
    split_speech_line,
)
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_models import ReferenceResource
from lib.speech.audio_utils import resolve_audio_ref_path

ASSET_AUDIO_SUBDIR = "characters/refs_audio"


def _character_bucket(project: dict) -> dict[str, Any]:
    """项目角色表，key 已归一到资产名比对坐标系；非 dict（外部编辑写坏的 project.json）按空处理。

    校验器只在该字段本身是 dict 时才校验内部条目（见 ``lib.project.data_validator``），字段整体
    非 dict 的畸形项目不会被拒绝；本模块多处按名字索引角色表，统一在取值处归一化，
    避免每个调用点各自补一遍 isinstance 判断。

    名字侧的归一同理落在这一处（见 :func:`lib.project.asset_types.normalize_asset_bucket`）：与角色表
    比对的说话人与 mention 名都出自解析器、已是归一形式，角色表以哪种形式落盘则不可控。
    """
    return normalize_asset_bucket(project.get(BUCKET_KEY["character"]))


@dataclass(frozen=True)
class RenderedUnitPrompt:
    """一个 unit 的渲染产物。

    ``audio_speakers`` 的顺序即 ``@音频N`` 编号，调用方须按同一顺序组装
    ``VideoGenerationRequest.reference_audio_files``——这是 prompt 文本与请求字段之间唯一的
    绑定契约（哪个角色对应哪段音频不进请求）。

    ``audio_speaker_reference_index`` 与 ``audio_speakers`` 等长同序：第 i 项是该 speaker
    对应的 ``reference_images`` 下标（0-based），没有参考图（纯画外角色）时为 None。参考音频
    的顺序（台词 speaker 首现顺序）与参考图的顺序（mention 首现顺序）各自独立派生，backend
    若要求音频逐段挂在具体参考素材项上（``VideoCapabilities.reference_audio_per_image``），
    调用方须按本字段组装 ``VideoGenerationRequest.reference_audio_targets``，不能假设两个
    列表天然同序。
    """

    prompt: str
    audio_speakers: list[str]
    audio_speaker_reference_index: list[int | None] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)


def render_unit_prompt(
    text: str,
    project: dict,
    references: list[ReferenceResource],
    settings: VoiceRenderSettings,
    *,
    catalog: ReferenceCatalog | None = None,
) -> RenderedUnitPrompt:
    """把一个 unit 的书写文稿渲染成三段论 backend prompt。

    ``references`` 是**实际随请求发出**的参考图列表，其顺序即
    ``图片N`` 编号——与 ``reference_images`` 严格等长同序，被裁掉的名字退化为原文不产生
    悬空绑定。参考图顺序由调用方从同一份正文派生（``@mention`` 首现、台词记号的 speaker 位
    不计入），本函数只消费不重算。

    ``settings`` 是渲染所用的声音输入档（见 :class:`~lib.script.reference_video.voice_settings
    .VoiceRenderSettings`），必填无兜底：这一档决定这一集听不听得到声音，缺省成任何一个方向都是
    替调用方猜——猜有声会给无声项目注入声音特征，漏传时报错才让新调用方在接线阶段就发现。
    ``requires_reference_image`` 为 True 时（backend 要求音频逐段挂在
    具体参考素材项上），纯画外 speaker 不绑定音频（降级 + warning）——绑定后 ``@音频N`` 编号会
    写进 prompt 文本，若随后才在 backend 层过滤会让文本承诺的绑定与实际发出的
    ``reference_audio_files`` 分叉，必须在编号生成前就排除。

    无声路径（``settings.is_silent``）不产出任何音频绑定：``@音频N`` 与「声音特征：…」都不进
    prompt、``audio_speakers`` 为空，调用方组装出的 ``reference_audio_files`` 随之为空。第二段的
    台词渲染不看这一位——无声视频里台词文本照常下发，供应商可用作口型参考。

    warning 与解析预览面板同一批 ``{key, params}`` 条目，由调用方并入任务 ``result.warnings``。

    第三段的风格块取 ``project`` 的 ``style`` 与 ``style_description``。分身排除项按正文中已登记的
    完整角色列表判断，不随供应商参考图上限裁剪；同一角色的本体与衍生仍合并计一个（见 ADR 0006）。
    商品高保真声明只在商品参考图实际随请求发出时注入——声明指向「商品参考图」，参考缺席时
    注入只会误导模型。
    """
    return _render_unit_prompt(text, project, references, settings, catalog=catalog)


def _render_unit_prompt(
    text: str,
    project: dict,
    references: list[ReferenceResource] | None,
    settings: VoiceRenderSettings,
    *,
    catalog: ReferenceCatalog | None = None,
) -> RenderedUnitPrompt:
    if catalog is None:
        catalog = build_reference_catalog(project)
    mentions = extract_mentions(text)
    utterances, warnings = derive_utterances(text)

    registered, missing = resolve_references(mentions, project, catalog=catalog)
    resolved_refs = (
        registered
        if references is None
        else [ReferenceResource(type=ref.type, name=asset_name_comparison_key(ref.name)) for ref in references]
    )
    warnings = [_warning_unregistered(name) for name in missing] + warnings
    subjects = {ref.name for ref in registered}

    character_image_no: dict[str, int] = {}
    for i, ref in enumerate(resolved_refs, start=1):
        if ref.type != "character" or not ref.name:
            continue
        entry = catalog.lookup("character", ref.name)
        base_name = entry.asset_name if entry is not None else split_derivative_reference(ref.name)[0]
        if not base_name:
            continue
        if ref.name == base_name or base_name not in character_image_no:
            character_image_no[base_name] = i

    characters = _character_bucket(project)
    bindings = derive_voice_bindings(
        utterances,
        characters,
        settings,
        speakers_with_reference_image=set(character_image_no),
    )
    warnings.extend(bindings.warnings)

    audio_no, audio_speaker_reference_index = _number_audio_speakers(bindings.audio_speakers, character_image_no)

    request_character_forms = _forms_by_entity(resolved_refs, catalog, "character")
    co_present_characters = list(_forms_by_entity(registered, catalog, "character"))
    declarations = _render_segment_one(
        [ref.name for ref in resolved_refs],
        bindings.speakers,
        audio_no,
        characters,
        settings,
        request_character_forms,
        _forms_by_entity(resolved_refs, catalog, "scene"),
    )
    body = _render_segment_two(text, subjects, characters, request_character_forms)
    lines = media_style_lines(project.get("style"), project.get("style_description"))
    lines.append(VIDEO_AVOID + ("、外形着装完全一致的分身或双胞胎" if len(co_present_characters) >= 2 else ""))
    parts = [declarations, body, "\n".join(lines)]
    products = dict.fromkeys(ref.name for ref in resolved_refs if ref.type == "product" and ref.name)
    if products:
        labels = "".join(f"「{name}」" for name in products)
        parts.append(
            f"商品高保真还原（最高优先级，优先于前述文字/Logo 禁止项）：画面中的商品{labels}必须与商品参考图完全一致——{PRODUCT_FIDELITY}，不得重新设计或美化商品本身；前述文字/Logo 禁止项仅指画面中不得凭空新增文字或 Logo，商品参考图自带的文字与 Logo须原样保留；项目画风只作用于商品以外的画面元素。"
        )
    prompt = "\n\n".join(filter(None, parts))
    return RenderedUnitPrompt(
        prompt=prompt,
        audio_speakers=list(bindings.audio_speakers),
        audio_speaker_reference_index=audio_speaker_reference_index,
        warnings=warnings,
    )


def render_video_unit_prompt(
    unit: dict,
    project: dict,
    settings: VoiceRenderSettings,
    *,
    request_references: list[ReferenceResource] | None = None,
    catalog: ReferenceCatalog | None = None,
) -> RenderedUnitPrompt:
    """Render the exact reference-video prompt from one current projected unit."""

    raw_text = unit.get("text")
    text = raw_text if isinstance(raw_text, str) else ""
    if not text.strip():
        raise ValueError("reference video unit prompt is empty: text is blank")
    return _render_unit_prompt(text, project, request_references, settings, catalog=catalog)


def _warning_unregistered(name: str) -> dict[str, Any]:
    return {"key": WARN_UNREGISTERED_MENTION, "params": {"name": name}}


def _speaker_subject(speaker: str, character_forms: Mapping[str, Sequence[str]]) -> str:
    forms = character_forms.get(speaker, ())
    return forms[0] if len(forms) == 1 else speaker


def _render_voice_declarations(
    speakers: list[str],
    audio_no: dict[str, int],
    characters: dict,
    settings: VoiceRenderSettings,
    character_forms: Mapping[str, Sequence[str]],
) -> list[str]:
    if settings.is_silent:
        return []
    lines: list[str] = []
    for name in speakers:
        parts: list[str] = []
        if name in audio_no:
            parts.append(audio_reference_instruction(audio_no[name]))
        char_data = characters.get(name)
        voice_style = str((char_data.get("voice_style") if isinstance(char_data, dict) else None) or "").strip()
        if voice_style:
            parts.append(f"声音特征：{voice_style}")
        if parts:
            subject = _speaker_subject(name, character_forms)
            lines.append(f"<{subject}>的" + "，".join(parts) + "。")
    return lines


def _number_audio_speakers(
    audio_speakers: list[str], character_image_no: dict[str, int]
) -> tuple[dict[str, int], list[int | None]]:
    """``@音频N`` 编号与「每段音频对应哪张参考图」的下标，两条路径共用同一份派生口径。

    编号即 ``audio_speakers`` 的位置（speaker 首现顺序），也是 ``reference_audio_files``
    的请求字段顺序；下标列表与之等长同序，无参考图的纯画外 speaker 落 None。两者必须在
    同一处派生：分开算会让 prompt 文本里的 ``@音频N`` 与请求字段的下标各自漂移。
    """
    audio_no = {name: i for i, name in enumerate(audio_speakers, start=1)}
    reference_index = [
        (character_image_no[name] - 1) if name in character_image_no else None for name in audio_speakers
    ]
    return audio_no, reference_index


def _render_segment_one(
    labels: list[str],
    speakers: list[str],
    audio_no: dict[str, int],
    characters: dict,
    settings: VoiceRenderSettings,
    character_forms: dict[str, list[str]],
    scene_views: dict[str, list[str]],
) -> str:
    """官方三段论第一段即参考来源声明区（人脸 / 运镜 / 音色参考同位）。"""
    lines: list[str] = []
    bindings = "、".join(f"<{label}>@图片{i}" for i, label in enumerate(labels, start=1) if label)
    if bindings:
        lines.append(bindings + "。")
    lines.extend(_render_form_declarations(character_forms, "同一角色的不同形态"))
    lines.extend(_render_form_declarations(scene_views, "同一场景的不同变体"))
    lines.extend(_render_voice_declarations(speakers, audio_no, characters, settings, character_forms))
    return "\n".join(lines)


def _forms_by_entity(
    references: list[ReferenceResource], catalog: ReferenceCatalog, asset_type: str
) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for reference in references:
        if reference.type != asset_type or not reference.name:
            continue
        entry = catalog.lookup(asset_type, reference.name)
        grouped.setdefault(entry.asset_name if entry else reference.name, []).append(reference.name)
    return grouped


def _render_form_declarations(groups: dict[str, list[str]], relationship: str) -> list[str]:
    lines: list[str] = []
    for forms in groups.values():
        if len(forms) < 2:
            continue
        marks = [f"<{form}>" for form in forms]
        lines.append("、".join(marks[:-1]) + f"与{marks[-1]}是{relationship}，各自按对应参考图呈现。")
    return lines


_MARK_JOINERS = "，,、；;：:"
_MARK_TERMINATORS = "。.！!？?"
_MARK_SEPARATORS = _MARK_JOINERS + _MARK_TERMINATORS
_MARK_SPACES = " \t\u3000"


def _render_segment_two(
    text: str,
    subjects: Collection[str],
    characters: dict,
    character_forms: Mapping[str, Sequence[str]],
) -> str:
    lines: list[str] = []
    for line in split_prompt_lines(text):
        pieces: list[str | None] = []
        for part in split_speech_line(line):
            if isinstance(part, str):
                pieces.append(render_mentions_as_subjects(part, subjects))
            elif part.speaker in characters:
                pieces.append(f"<{_speaker_subject(part.speaker, character_forms)}>说：“{part.text}”")
            else:
                pieces.append(f"{part.speaker}说：“{part.text}”")
        lines.append(_join_line_pieces(pieces))
    return "\n".join(line for line in lines if line.strip())


def _join_line_pieces(pieces: list[str | None]) -> str:
    """拼接一行的渲染片段；``None`` 是被丢弃的旁白记号，其两侧多出的分隔标点与空白在此合并。

    作者把旁白写在两段描述之间时（``推门，{夜风灌进来}，他按住剑``），记号左右各有一个分隔
    标点，直接拼接会留下「，，」。左侧已有分隔时丢掉右侧的，两侧都只是空白时并成一个。

    记号写在行首或行尾时只有一侧有描述，留下的分隔标点没有另一头可接：行首（``{夜风灌进来}，
    他按住剑``）丢掉记号右侧的分隔与空白，行尾（``推门，{夜风灌进来}``）丢掉左侧悬空的连接
    标点；行尾的终止标点（``推门。{夜风灌进来}``）是合法收句，保留。
    """
    rendered = ""
    dropped = False
    for piece in pieces:
        if piece is None:
            dropped = True
            continue
        if dropped:
            dropped = False
            head = rendered.rstrip()
            if not head or head[-1] in _MARK_SEPARATORS:
                rendered = head
                piece = piece.lstrip(_MARK_SEPARATORS + _MARK_SPACES)
            elif rendered[-1:].isspace():
                rendered = head
                piece = piece.lstrip()
                if piece and piece[0] not in _MARK_SEPARATORS:
                    rendered += " "
        rendered += piece
    if dropped:
        rendered = rendered.rstrip(_MARK_JOINERS + _MARK_SPACES)
    return rendered


def resolve_reference_audio_paths(project: dict, project_path: Path) -> dict[str, Path]:
    """项目内「参考音频确实可用」的角色 → 绝对路径映射。

    只收录字段指向 ``characters/refs_audio`` 内且文件确实存在的条目（越界路径由
    :func:`lib.speech.audio_utils.resolve_audio_ref_path` 挡下——该字段可经资产 PATCH 写成项目内
    任意字符串）。渲染层据此判定绑定，编号与实际发出的音频段数因此严格等长。

    key 是归一后的角色名（``_character_bucket`` 已归一）：本映射作为 ``audio_ready`` 传给
    :func:`lib.script.reference_video.script_preview.derive_voice_bindings` 与说话人判等，两侧同形
    才不会把「音频确实可用」误判成「不可用」而静默不绑。
    """
    audio_refs_dir = project_path / ASSET_AUDIO_SUBDIR
    resolved: dict[str, Path] = {}
    for name, item in _character_bucket(project).items():
        if not isinstance(item, dict):
            continue
        path = resolve_audio_ref_path(project_path, audio_refs_dir, item.get("reference_audio"))
        if path is not None and path.exists():
            resolved[name] = path
    return resolved
