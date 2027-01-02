"""剪映草稿产物的落盘形态、验收与下载打包。

产物是一个 zip，只存草稿文件、生成出来的定格静帧和一份素材索引，不复制项目里的视频与旁白配音：

- ``draft/``：pyJianYingDraft 写出的草稿文件。素材路径写成 ``{{ARCREEL_JIANYING_ASSETS}}/<素材名>`` 占位符；
- ``assets/``：项目素材和定格延长用的出点帧静帧；
- ``arcreel_jianying_draft.json``：素材名到来源的索引，来源是项目内不可变的版本快照路径，或产物内自带。

下载时才代入本机草稿目录、草稿名与剪映版本（5.x 用 ``draft_content.json``，6+ 用 ``draft_info.json``），
并把项目里的素材一起打进下载包。

剪映首页在草稿第一次打开前不读草稿内容：卡片时长取 ``draft_meta_info.json`` 的 ``tm_duration``，封面取草稿目录里的
``draft_cover.jpg``。时长在下载时写入，封面随产物保存。
"""

import json
import os
import shutil
import unicodedata
import uuid
import zipfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pyJianYingDraft as draft
from pyJianYingDraft import (
    AudioMaterial,
    AudioSegment,
    ClipSettings,
    CropSettings,
    FontType,
    TextBorder,
    TextSegment,
    TextShadow,
    TextStyle,
    TrackSpec,
    TrackType,
    TransitionType,
    VideoMaterial,
    VideoSegment,
    trange,
)

from lib.edit_timeline.transitions import transition_preset
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.jianying_draft.media_probe import (
    ProbedAudioMedia,
    ProbedVideoMedia,
    probe_audio_media,
    probe_video_media,
)
from lib.jianying_draft.placement import DraftPlacement, PlacedClip, stack_tracks
from lib.subtitle_style.baseline import SubtitleStyleBaseline, subtitle_style_baseline

type JianyingVersion = Literal["5", "6"]

ASSETS_PLACEHOLDER = "{{ARCREEL_JIANYING_ASSETS}}"
INDEX_NAME = "arcreel_jianying_draft.json"
DRAFT_DIR = "draft"
ASSETS_DIR = "assets"
CONTENT_NAME = "draft_content.json"
META_NAME = "draft_meta_info.json"
COVER_NAME = "draft_cover.jpg"
INDEX_FORMAT = 1

SUBTITLE_TRACK = "字幕"
NARRATION_TRACK = "旁白"
AUDIO_TRACK_NAMES = {"music": "BGM", "sfx": "音效", "ambience": "环境音", "voiceover": "外部配音"}
SUBTITLE_FONT = FontType.SourceHanSansCN_Bold

_MAX_SUBTITLE_TRACK_Y = 0.85
_STREAM_CHUNK_BYTES = 1024 * 1024
_STORED_SUFFIXES = frozenset(
    {
        ".mp4",
        ".webm",
        ".mov",
        ".avi",
        ".mkv",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".mp3",
        ".m4a",
        ".aac",
        ".ogg",
        ".opus",
        ".flac",
    }
)


class JianyingDraftArchiveError(ValueError):
    """剪映草稿产物不符合约定的形态，或它引用的项目素材已不在。"""


def canvas_size(aspect_ratio: str) -> tuple[int, int]:
    """项目画幅对应的草稿画布：短边 1080。"""
    try:
        width_ratio, height_ratio = (float(part) for part in aspect_ratio.split(":"))
    except ValueError:
        width_ratio, height_ratio = 9.0, 16.0
    if width_ratio <= 0 or height_ratio <= 0:
        width_ratio, height_ratio = 9.0, 16.0
    if width_ratio >= height_ratio:
        return round(1080 * width_ratio / height_ratio / 2) * 2, 1080
    return 1080, round(1080 * height_ratio / width_ratio / 2) * 2


def _subtitle_track_step(baseline: SubtitleStyleBaseline, track_count: int) -> float:
    if track_count <= 1:
        return 0.0
    return min(baseline.extra_track_raise, (_MAX_SUBTITLE_TRACK_Y - baseline.transform_y) / (track_count - 1))


def _subtitle_style(baseline: SubtitleStyleBaseline) -> tuple[TextStyle, TextBorder, TextShadow]:
    return (
        TextStyle(
            size=baseline.size,
            color=(1.0, 1.0, 1.0),
            align=1,
            bold=True,
            auto_wrapping=True,
            max_line_width=baseline.max_line_width,
        ),
        TextBorder(color=(0.0, 0.0, 0.0), width=30.0),
        TextShadow(color=(0.0, 0.0, 0.0), alpha=0.7, diffuse=8.0, distance=3.0, angle=-45.0),
    )


def _track_name(base: str, index: int) -> str:
    """同类的第一条轨用基本名，之后依次编号：旁白、旁白 2、旁白 3……"""
    return base if index == 0 else f"{base} {index + 1}"


@dataclass(frozen=True, slots=True)
class _StagedAsset:
    """一次素材登记结果：``source`` 供文件头探测，``staged_path`` 供草稿写入占位符改写。"""

    source: Path
    staged_path: str
    name: str


class _AssetStaging:
    """把草稿引用的文件分配在草稿内唯一的素材名；仅需要随产物打包的素材才落盘暂存。"""

    def __init__(self, directory: Path, project_dir: Path) -> None:
        self.directory = directory
        self._directory_abs = os.path.abspath(str(directory))
        self._project_dir = project_dir
        self._by_project_path: dict[str, _StagedAsset] = {}
        self._names: set[str] = set()
        self.index: dict[str, dict[str, object]] = {}

    @property
    def staged_prefix(self) -> str:
        return self._directory_abs + os.sep

    def _allocate_name(self, name: str) -> str:
        # 下载包也可能解压到不区分大小写或 Unicode 规范形式的卷。
        stem, suffix = os.path.splitext(name)
        counter = 0
        while True:
            candidate = f"{stem}_{counter}{suffix}" if counter else name
            counter += 1
            key = unicodedata.normalize("NFC", candidate).casefold()
            if key in self._names:
                continue
            self._names.add(key)
            return candidate

    def _stage(self, source: Path, name: str, *, link: bool) -> str:
        stem, suffix = os.path.splitext(name)
        counter = 0
        while True:
            candidate = f"{stem}_{counter}{suffix}" if counter else name
            counter += 1
            key = unicodedata.normalize("NFC", candidate).casefold()
            if key in self._names:
                continue
            target = self.directory / candidate
            if link:
                try:
                    target.hardlink_to(source)
                except FileExistsError:
                    continue
                except OSError:
                    link = False
            if not link:
                # 目标可能已经是其他素材的硬链接，绝不能以覆盖模式打开。
                try:
                    with source.open("rb") as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                except FileExistsError:
                    continue
                shutil.copystat(source, target)
            self._names.add(key)
            return candidate

    def project_file(self, relative_path: str) -> _StagedAsset:
        asset = self._by_project_path.get(relative_path)
        if asset is None:
            try:
                source = safe_join(self._project_dir, relative_path, require_file=True)
            except (PathTraversalError, FileNotFoundError) as exc:
                raise JianyingDraftArchiveError(f"草稿素材不在项目内或已不存在：{relative_path}") from exc
            bundled = relative_path.startswith(("materials/", "bgm/"))
            if bundled:
                name = self._stage(source, source.name, link=True)
                self.index[name] = {"bundled": True}
            else:
                # 不打包进草稿产物的项目素材只改写为占位符，跳过在临时工作目录里创建硬链接。
                if not os.access(source, os.R_OK):
                    raise JianyingDraftArchiveError(f"草稿素材不可读取：{relative_path}")
                name = self._allocate_name(source.name)
                self.index[name] = {"project": relative_path}
            asset = _StagedAsset(source=source, staged_path=os.path.join(self._directory_abs, name), name=name)
            self._by_project_path[relative_path] = asset
        return asset

    def bundled_file(self, source: Path, name: str) -> _StagedAsset:
        name = self._stage(source, name, link=False)
        self.index[name] = {"bundled": True}
        staged_file = self.directory / name
        return _StagedAsset(source=staged_file, staged_path=os.path.join(self._directory_abs, name), name=name)


def _build_video_material(asset: _StagedAsset, probed: ProbedVideoMedia) -> VideoMaterial:
    material = VideoMaterial.__new__(VideoMaterial)
    material.material_id = uuid.uuid4().hex
    material.local_material_id = ""
    material.material_name = asset.name
    material.path = asset.staged_path
    material.crop_settings = CropSettings()
    material.material_type = probed.material_type
    material.duration = probed.duration_us
    material.width = probed.width
    material.height = probed.height
    return material


def _build_audio_material(asset: _StagedAsset, probed: ProbedAudioMedia) -> AudioMaterial:
    material = AudioMaterial.__new__(AudioMaterial)
    material.material_id = uuid.uuid4().hex
    material.material_name = asset.name
    material.path = asset.staged_path
    material.duration = probed.duration_us
    return material


class _MaterialFactory:
    """按源文件缓存探测结果；优先轻量读头，不支持时自动回退到 ``pyJianYingDraft`` 原生构造。"""

    def __init__(self) -> None:
        self._videos: dict[Path, ProbedVideoMedia] = {}
        self._audios: dict[Path, ProbedAudioMedia] = {}

    def video(self, asset: _StagedAsset) -> VideoMaterial:
        probed = self._videos.get(asset.source)
        if probed is not None:
            return _build_video_material(asset, probed)
        probed = probe_video_media(asset.source)
        if probed is not None:
            self._videos[asset.source] = probed
            return _build_video_material(asset, probed)
        material = VideoMaterial(str(asset.source), material_name=asset.name)
        material.path = asset.staged_path
        self._videos[asset.source] = ProbedVideoMedia(
            material_type=material.material_type,
            width=material.width,
            height=material.height,
            duration_us=material.duration,
        )
        return material

    def audio(self, asset: _StagedAsset) -> AudioMaterial:
        probed = self._audios.get(asset.source)
        if probed is not None:
            return _build_audio_material(asset, probed)
        probed = probe_audio_media(asset.source)
        if probed is not None:
            self._audios[asset.source] = probed
            return _build_audio_material(asset, probed)
        material = AudioMaterial(str(asset.source), material_name=asset.name)
        material.path = asset.staged_path
        self._audios[asset.source] = ProbedAudioMedia(duration_us=material.duration)
        return material


def _rewrite_material_paths(content: Mapping[str, Any], prefix: str, replacement: str) -> None:
    for material in _asset_materials(content):
        path = material["path"]
        if path.startswith(prefix):
            material["path"] = replacement + path.removeprefix(prefix)


def _attach_transition(segments: list[VideoSegment], clip: PlacedClip) -> None:
    """转场挂在片段的最后一段画面上：有定格延长时是出点帧静帧，否则是源素材那一段。"""
    transition = clip.transition_to_next
    if transition is None or not segments:
        return
    segments[-1].add_transition(
        TransitionType[transition_preset(transition.type).jianying], duration=transition.duration_us
    )


def write_jianying_draft(
    placement: DraftPlacement,
    *,
    project_dir: Path,
    width: int,
    height: int,
    hold_frames: Mapping[str, Path],
    with_narration_track: bool,
    cover: Path | None = None,
    output: Path,
    workspace: Path,
) -> None:
    """把摆好的片段写成剪映草稿产物；``hold_frames`` 按剪辑片段 ID 给出定格用的出点帧静帧，``cover`` 是首页封面。

    始终至少有一条字幕轨，带旁白版本至少有一条旁白轨；旁白或字幕互相重叠时按需增轨，每条轨内不重叠。
    重叠音频分轨，音量与淡入淡出写进片段的音量与淡入淡出字段。
    草稿目录与素材暂存都放在 ``workspace`` 下，由调用方负责清理。
    """
    root = workspace
    staging = _AssetStaging(root / ASSETS_DIR, project_dir)
    staging.directory.mkdir()
    (root / "drafts").mkdir()
    script = draft.DraftFolder(str(root / "drafts")).create_draft(DRAFT_DIR, width=width, height=height)
    subtitle_tracks = stack_tracks(placement.subtitles) or ((),)
    narration_tracks = (stack_tracks(placement.narrations) or ((),)) if with_narration_track else ()
    audio_tracks = stack_tracks(placement.audio_clips)
    audio_names = []
    counts: dict[str, int] = {}
    for lane in audio_tracks:
        roles = {item.role for item in lane}
        base = AUDIO_TRACK_NAMES[lane[0].role] if len(roles) == 1 else "音频"
        counts[base] = counts.get(base, 0) + 1
        audio_names.append(_track_name(base, counts[base] - 1))
    tracks = [
        TrackSpec(TrackType.video),
        *(TrackSpec(TrackType.text, _track_name(SUBTITLE_TRACK, index)) for index in range(len(subtitle_tracks))),
        *(TrackSpec(TrackType.audio, _track_name(NARRATION_TRACK, index)) for index in range(len(narration_tracks))),
        *(TrackSpec(TrackType.audio, name) for name in audio_names),
    ]
    script.append_tracks(tracks)

    materials = _MaterialFactory()

    for clip in placement.clips:
        segments: list[VideoSegment] = []
        duration = clip.source_duration_us + (clip.hold_us if clip.is_image else 0)
        if duration > 0:
            segments.append(
                VideoSegment(
                    materials.video(staging.project_file(clip.video_path)),
                    trange(clip.start_us, duration),
                    source_timerange=trange(0 if clip.is_image else clip.source_in_us, duration),
                    volume=clip.volume,
                )
            )
        if clip.hold_us > 0 and not clip.is_image:
            still = staging.bundled_file(hold_frames[clip.clip_id], f"hold_{clip.clip_id}.png")
            segments.append(
                VideoSegment(
                    materials.video(still),
                    trange(clip.hold_start_us, clip.hold_us),
                    source_timerange=trange(0, clip.hold_us),
                )
            )
        _attach_transition(segments, clip)
        for segment in segments:
            script.add_segment(segment)

    for index, track in enumerate(narration_tracks):
        for narration in track:
            script.add_segment(
                AudioSegment(
                    materials.audio(staging.project_file(narration.audio_path)),
                    trange(narration.start_us, narration.duration_us),
                    source_timerange=trange(0, narration.duration_us),
                ),
                _track_name(NARRATION_TRACK, index),
            )

    for index, track in enumerate(audio_tracks):
        for sound in track:
            material = materials.audio(staging.project_file(sound.audio_path))
            # Registration uses microseconds while the draft library rounds probe results to milliseconds.
            material.duration = max(material.duration, sound.source_in_us + sound.duration_us)
            segment = AudioSegment(
                material,
                trange(sound.start_us, sound.duration_us),
                source_timerange=trange(sound.source_in_us, sound.duration_us),
                volume=sound.volume,
            )
            if sound.fade_in_us or sound.fade_out_us:
                segment.add_fade(sound.fade_in_us, sound.fade_out_us)
            script.add_segment(segment, audio_names[index])

    baseline = subtitle_style_baseline(width, height)
    style, border, shadow = _subtitle_style(baseline)
    step = _subtitle_track_step(baseline, len(subtitle_tracks))
    for index, track in enumerate(subtitle_tracks):
        position = ClipSettings(transform_y=baseline.transform_y + index * step)
        for subtitle in track:
            script.add_segment(
                TextSegment(
                    text=subtitle.text,
                    timerange=trange(subtitle.start_us, subtitle.duration_us),
                    font=SUBTITLE_FONT,
                    style=style,
                    border=border,
                    shadow=shadow,
                    clip_settings=position,
                ),
                _track_name(SUBTITLE_TRACK, index),
            )
    script.save()

    draft_dir = root / "drafts" / DRAFT_DIR
    content_path = draft_dir / CONTENT_NAME
    content = json.loads(content_path.read_text(encoding="utf-8"))
    _rewrite_material_paths(content, staging.staged_prefix, f"{ASSETS_PLACEHOLDER}/")
    content_path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    if cover is not None:
        shutil.copy2(cover, draft_dir / COVER_NAME)

    index = {"format": INDEX_FORMAT, "duration_us": placement.duration_us, "assets": staging.index}
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(INDEX_NAME, json.dumps(index, ensure_ascii=False))
        for file in sorted(draft_dir.rglob("*")):
            if file.is_file():
                archive.write(file, f"{DRAFT_DIR}/{file.relative_to(draft_dir).as_posix()}")
        for name, source in staging.index.items():
            if source.get("bundled") is True:
                archive.write(staging.directory / name, f"{ASSETS_DIR}/{name}", zipfile.ZIP_STORED)


def _read_index(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        index = json.loads(archive.read(INDEX_NAME).decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError) as exc:
        raise JianyingDraftArchiveError("剪映草稿产物缺少可读的素材索引") from exc
    if not isinstance(index, dict) or index.get("format") != INDEX_FORMAT or not isinstance(index.get("assets"), dict):
        raise JianyingDraftArchiveError("剪映草稿产物的素材索引格式不受支持")
    return index


def _read_content(archive: zipfile.ZipFile) -> dict[str, Any]:
    try:
        content = json.loads(archive.read(f"{DRAFT_DIR}/{CONTENT_NAME}").decode("utf-8"))
    except (KeyError, UnicodeDecodeError, ValueError) as exc:
        raise JianyingDraftArchiveError("剪映草稿产物缺少可读的草稿内容") from exc
    if not isinstance(content, dict):
        raise JianyingDraftArchiveError("剪映草稿产物的草稿内容不是对象")
    return content


def _asset_materials(content: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    materials = content.get("materials")
    for group in ("videos", "audios"):
        entries = materials.get(group) if isinstance(materials, Mapping) else None
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                yield entry


def _resolve_project_asset(project_dir: Path, source: Mapping[str, object]) -> Path:
    relative = source.get("project")
    if not isinstance(relative, str):
        raise JianyingDraftArchiveError("剪映草稿产物的素材来源无效")
    try:
        return safe_join(project_dir, relative, require_file=True)
    except (PathTraversalError, FileNotFoundError) as exc:
        raise JianyingDraftArchiveError(f"剪映草稿引用的项目素材已不存在：{relative}") from exc


def verify_jianying_draft(path: Path, *, project_dir: Path, expected_duration_us: int) -> None:
    """验收剪映草稿产物：素材路径全是占位符且都能找到来源，主视频轨总长等于剪辑时间线时长。"""
    with zipfile.ZipFile(path) as archive:
        assets = _read_index(archive)["assets"]
        content = _read_content(archive)
        names = set(archive.namelist())
    for material in _asset_materials(content):
        material_path = material["path"]
        name = material_path.removeprefix(f"{ASSETS_PLACEHOLDER}/")
        if name == material_path or name not in assets:
            raise JianyingDraftArchiveError(f"草稿素材路径没有写成占位符：{material_path}")
    for name, source in assets.items():
        if source.get("bundled") is True:
            if f"{ASSETS_DIR}/{name}" not in names:
                raise JianyingDraftArchiveError(f"剪映草稿产物缺少自带素材：{name}")
        else:
            _resolve_project_asset(project_dir, source)
    video_end = 0
    for track in content.get("tracks") or []:
        if isinstance(track, Mapping) and track.get("type") == "video":
            for segment in track.get("segments") or []:
                target = segment.get("target_timerange") if isinstance(segment, Mapping) else None
                if isinstance(target, Mapping):
                    video_end = max(video_end, int(target["start"]) + int(target["duration"]))
    if video_end != expected_duration_us:
        raise JianyingDraftArchiveError(
            f"草稿主视频轨时长 {video_end} 微秒与剪辑时间线时长 {expected_duration_us} 微秒不一致"
        )


def package_jianying_draft(
    path: Path,
    *,
    project_dir: Path,
    draft_root: str,
    draft_name: str,
    jianying_version: JianyingVersion,
    output: Path,
) -> None:
    """把剪映草稿产物代入本机草稿目录与剪映版本，连同项目素材打成可直接解压进剪映草稿目录的 zip。"""
    assets_dir = f"{draft_root.rstrip('/\\')}/{draft_name}/{ASSETS_DIR}"
    content_name = "draft_info.json" if jianying_version == "6" else CONTENT_NAME
    with zipfile.ZipFile(path) as archive, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as packed:
        index = _read_index(archive)
        assets = index["assets"]
        content = _read_content(archive)
        _rewrite_material_paths(content, f"{ASSETS_PLACEHOLDER}/", f"{assets_dir}/")
        packed.writestr(f"{draft_name}/{content_name}", json.dumps(content, ensure_ascii=False))
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith(f"{DRAFT_DIR}/"):
                continue
            relative = info.filename.removeprefix(f"{DRAFT_DIR}/")
            if relative == CONTENT_NAME:
                continue
            data = archive.read(info)
            if relative == META_NAME:
                data = json.dumps(json.loads(data) | {"tm_duration": index["duration_us"]}, ensure_ascii=False)
            packed.writestr(f"{draft_name}/{relative}", data)
        for name, source in assets.items():
            target = f"{draft_name}/{ASSETS_DIR}/{name}"
            compression = zipfile.ZIP_STORED if Path(name).suffix.lower() in _STORED_SUFFIXES else zipfile.ZIP_DEFLATED
            if source.get("bundled") is True:
                src_info = archive.getinfo(f"{ASSETS_DIR}/{name}")
                dst_info = zipfile.ZipInfo(target, date_time=src_info.date_time)
                dst_info.compress_type = compression
                dst_info.external_attr = src_info.external_attr
                with (
                    archive.open(src_info, "r") as src_stream,
                    packed.open(dst_info, "w", force_zip64=src_info.file_size >= zipfile.ZIP64_LIMIT) as dst_stream,
                ):
                    shutil.copyfileobj(src_stream, dst_stream, length=_STREAM_CHUNK_BYTES)
            else:
                packed.write(_resolve_project_asset(project_dir, source), target, compress_type=compression)


__all__ = [
    "ASSETS_PLACEHOLDER",
    "AUDIO_TRACK_NAMES",
    "NARRATION_TRACK",
    "SUBTITLE_FONT",
    "SUBTITLE_TRACK",
    "JianyingDraftArchiveError",
    "JianyingVersion",
    "canvas_size",
    "package_jianying_draft",
    "verify_jianying_draft",
    "write_jianying_draft",
]
