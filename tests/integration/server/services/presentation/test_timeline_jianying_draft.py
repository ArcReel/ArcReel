"""由剪辑时间线生成剪映草稿：字段级映射、下载时代入本机目录与剪映版本、产物时效、登记版本与导出前阻断。"""

import asyncio
import json
import os
import shutil
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pyJianYingDraft import AudioMaterial, VideoMaterial
from pyJianYingDraft import TransitionType as JianyingTransition

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactStatus,
)
from lib.bgm.service import BgmLibraryService
from lib.edit_timeline import EditTimelineService
from lib.edit_timeline.operations import (
    AddAudio,
    SetHold,
    SetSubtitle,
    SetTransition,
    SetTrim,
    TransitionSpec,
    TrimSpec,
)
from lib.edit_timeline.store import EditTimelineStore
from lib.edit_timeline.subtitles import PlacedSubtitle
from lib.jianying_draft.archive import verify_jianying_draft, write_jianying_draft
from lib.jianying_draft.errors import JianyingDraftError
from lib.jianying_draft.media_probe import probe_audio_media, probe_video_media
from lib.jianying_draft.placement import DraftPlacement, PlacedClip, PlacedNarration
from lib.material.materials import find_bgm_material
from server.services.presentation.timeline_jianying_draft import JianyingDraftJob, TimelineJianyingDraftService
from tests.factories import (
    make_test_video,
    make_test_video_with_audio_tail,
    run_bundled_ffmpeg,
    wav_bytes,
)
from tests.integration.server.services.presentation.timeline_render_support import (
    CREATOR,
    _install_narration,
    _install_video,
    edited_timeline,
    narration_segment,
    setup_project,
    write_json,
)

PLACEHOLDER = "{{ARCREEL_JIANYING_ASSETS}}/"


def _draft_content(archive_path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(archive_path) as archive:
        return json.loads(archive.read("draft/draft_content.json"))


def _track(content: dict[str, Any], kind: str, name: str | None = None) -> dict[str, Any]:
    return next(
        track for track in content["tracks"] if track["type"] == kind and (name is None or track.get("name") == name)
    )


def _materials(content: dict[str, Any], group: str) -> dict[str, dict[str, Any]]:
    return {material["id"]: material for material in content["materials"][group]}


def _timing(segment: dict[str, Any]) -> tuple[int, int]:
    return segment["target_timerange"]["start"], segment["target_timerange"]["duration"]


def _subtitles(content: dict[str, Any]) -> list[tuple[str, int, int, str]]:
    texts = _materials(content, "texts")
    rows = []
    for segment in _track(content, "text")["segments"]:
        material = json.loads(texts[segment["material_id"]]["content"])
        font = material["styles"][0]["font"]
        rows.append((material["text"], *_timing(segment), font["id"]))
    return rows


async def test_with_narration_draft_maps_trim_volume_hold_narration_and_subtitles(tmp_path: Path) -> None:
    pm, project_path = setup_project(tmp_path)
    timeline_id = await edited_timeline(pm)

    result = await TimelineJianyingDraftService(pm).render("demo", timeline_id, narration="with_narration")

    assert result.artifact_path == f"renders/episode_1/{timeline_id}/jianying_draft.with_narration.zip"
    assert (result.revision, result.duration) == (2, 3.0)
    content = _draft_content(project_path / result.artifact_path)
    assert (content["canvas_config"]["width"], content["canvas_config"]["height"]) == (1080, 1920)
    videos = _materials(content, "videos")
    main = _track(content, "video")["segments"]
    assert [
        (
            _timing(segment),
            (segment["source_timerange"]["start"], segment["source_timerange"]["duration"]),
            segment["volume"],
            videos[segment["material_id"]]["type"],
        )
        for segment in main
    ] == [
        ((0, 1_000_000), (500_000, 1_000_000), 0.5, "video"),
        ((1_000_000, 500_000), (0, 500_000), 1.0, "photo"),
        ((1_000_000 + 500_000, 1_500_000), (0, 1_500_000), 0.3, "video"),
    ]
    hold_material = videos[main[1]["material_id"]]
    assert hold_material["path"] == f"{PLACEHOLDER}hold_c1.png"

    narration = _track(content, "audio", "旁白")["segments"]
    audios = _materials(content, "audios")
    assert [_timing(segment) for segment in narration] == [(0, 1_200_000), (1_500_000, 1_500_000)]
    assert audios[narration[0]["material_id"]]["path"].startswith(PLACEHOLDER)
    assert [(issue.code, issue.clip_ids, issue.params) for issue in result.warnings] == [
        ("narration_overrun", ("c2",), {"cause": "timeline_end", "overflow": 0.5})
    ]
    assert _subtitles(content) == [
        ("旁白一句", 0, 1_200_000, "7265596643066516029"),
        ("第二段", 1_500_000, 1_500_000, "7265596643066516029"),
    ]
    assert _track(content, "text")["name"] == "字幕"
    assert all(material["path"].startswith(PLACEHOLDER) for material in [*videos.values(), *audios.values()])


async def test_overlapping_narrations_and_subtitles_get_extra_tracks_and_extra_subtitle_tracks_are_raised(
    tmp_path: Path,
) -> None:
    pm, project_path = setup_project(tmp_path)
    timeline_id = await edited_timeline(pm)
    await EditTimelineService(pm).edit(
        "demo",
        timeline_id,
        base_revision=2,
        summary="去掉定格",
        operations=[SetHold(op="set_hold", clip="c1", hold=0)],
        author=CREATOR,
    )

    result = await TimelineJianyingDraftService(pm).render("demo", timeline_id, narration="with_narration")

    content = _draft_content(project_path / result.artifact_path)
    audios = _materials(content, "audios")
    assert [
        (
            track["name"],
            [
                (_timing(segment), audios[segment["material_id"]]["name"].split("_v")[0])
                for segment in track["segments"]
            ],
        )
        for track in content["tracks"]
        if track["type"] == "audio"
    ] == [
        ("旁白", [((0, 1_200_000), "E1S01")]),
        ("旁白 2", [((1_000_000, 1_500_000), "E1S02")]),
    ]
    texts = _materials(content, "texts")
    assert [
        (
            track["name"],
            [
                (json.loads(texts[segment["material_id"]]["content"])["text"], *_timing(segment))
                for segment in track["segments"]
            ],
            [round(segment["clip"]["transform"]["y"], 6) for segment in track["segments"]],
        )
        for track in content["tracks"]
        if track["type"] == "text"
    ] == [
        ("字幕", [("旁白一句", 0, 1_200_000)], [-0.75]),
        ("字幕 2", [("第二段", 1_000_000, 1_500_000)], [-0.55]),
    ]
    assert {issue.code for issue in result.warnings} == {"narration_overrun"}


async def test_landscape_long_subtitles_fit_above_bottom_and_clear_each_other(tmp_path: Path) -> None:
    pm, project_path = setup_project(tmp_path)
    pm.update_project("demo", lambda project: project.update(aspect_ratio="16:9"))
    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    third = narration_segment("E1S03", "第三段")
    script["segments"].append(third)
    write_json(script_path, script)
    _install_video(project_path, third, 2.0)
    _install_narration(project_path, third, 1.2)

    editor = EditTimelineService(pm)
    timeline = (await editor.create_from_script("demo", episode=1, name="横屏", author=CREATOR)).timeline
    sentence = "清晨的阳光照亮山谷里的小路我们沿着河岸一直走到远处的那座石桥"
    trim = TrimSpec(source_in=0, source_out=0.4)
    await editor.edit(
        "demo",
        timeline.id,
        base_revision=1,
        summary="三段长字幕同时出现",
        operations=[
            SetTrim(op="set_trim", clip="c1", trim=trim),
            SetTrim(op="set_trim", clip="c2", trim=trim),
            SetSubtitle(op="set_subtitle", clip="c1", source="旁白一句", text=sentence),
            SetSubtitle(op="set_subtitle", clip="c2", source="第二段", text=sentence),
            SetSubtitle(op="set_subtitle", clip="c3", source="第三段", text=sentence),
        ],
        author=CREATOR,
    )

    result = await TimelineJianyingDraftService(pm).render("demo", timeline.id, narration="with_narration")

    content = _draft_content(project_path / result.artifact_path)
    width, height = content["canvas_config"]["width"], content["canvas_config"]["height"]
    assert (width, height) == (1920, 1080)
    segments = [_track(content, "text", name)["segments"][0] for name in ("字幕", "字幕 2", "字幕 3")]
    positions = [segment["clip"]["transform"]["y"] for segment in segments]
    assert positions == pytest.approx([-0.8, -0.56, -0.32])
    centers = [(1 + y) * height / 2 for y in positions]
    assert min(centers[1] - centers[0], centers[2] - centers[1]) >= 125

    texts = _materials(content, "texts")
    for segment, bottom_to_center in zip(segments, centers, strict=True):
        material = texts[segment["material_id"]]
        caption = json.loads(material["content"])
        assert caption["text"] == sentence
        em = caption["styles"][0]["size"] * 6.2 * width / 1080
        assert 36 <= em <= 46
        assert 2 * int(material["line_max_width"] * width / em) >= len(sentence)
        assert bottom_to_center >= 3 * em / 2


def test_nine_overlapping_landscape_subtitle_tracks_stay_on_canvas(tmp_path: Path) -> None:
    subtitles = tuple(PlacedSubtitle(0, 1_000_000, f"字幕{i}", f"c{i}") for i in range(9))
    output = tmp_path / "draft.zip"
    write_jianying_draft(
        DraftPlacement(duration_us=1_000_000, clips=(), narrations=(), subtitles=subtitles),
        project_dir=tmp_path,
        width=1920,
        height=1080,
        hold_frames={},
        with_narration_track=False,
        output=output,
        workspace=tmp_path,
    )
    positions = [
        track["segments"][0]["clip"]["transform"]["y"]
        for track in _draft_content(output)["tracks"]
        if track["type"] == "text"
    ]
    assert positions == pytest.approx([-0.8, -0.59375, -0.3875, -0.18125, 0.025, 0.23125, 0.4375, 0.64375, 0.85])


async def test_download_packages_local_paths_and_home_card_for_each_jianying_version(tmp_path: Path) -> None:
    first_video = tmp_path / "opening.mp4"
    # 仅第一段裁剪入点（0.5 秒）那一帧为红色，源片首帧、出点和第二段都是黑色。
    run_bundled_ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=black:size=64x64:duration=2:rate=10",
        "-vf",
        "drawbox=color=red:t=fill:enable='eq(n,5)'",
        "-c:v",
        "libx264",
        str(first_video),
    )
    pm, project_path = setup_project(tmp_path, first_video=first_video)
    timeline_id = await edited_timeline(pm)
    service = TimelineJianyingDraftService(pm)
    exported = await service.render("demo", timeline_id, narration="with_narration")
    stored = project_path / exported.artifact_path
    original = stored.read_bytes()

    for draft_root, jianying_version, assets_prefix, content_name in (
        ("/Users/me/Movies/JianyingPro Drafts", "6", "/Users/me/Movies/JianyingPro Drafts", "draft_info.json"),
        ("C:\\Users\\me\\JianyingPro Drafts\\", "5", "C:\\Users\\me\\JianyingPro Drafts", "draft_content.json"),
    ):
        directory = tmp_path / jianying_version
        directory.mkdir()
        package, name = await service.package_download(
            "demo",
            timeline_id,
            directory=directory,
            narration="with_narration",
            draft_root=draft_root,
            jianying_version=jianying_version,
        )
        try:
            assert name == "01_One_完整版_带旁白"
            assets_dir = f"{assets_prefix}/{name}/assets/"
            with zipfile.ZipFile(package) as archive:
                names = set(archive.namelist())
                content = json.loads(archive.read(f"{name}/{content_name}"))
                assert json.loads(archive.read(f"{name}/draft_meta_info.json"))["tm_duration"] == 3_000_000
                with archive.open(f"{name}/draft_cover.jpg") as file, Image.open(file) as cover:
                    assert cover.format == "JPEG"
                    assert cover.convert("RGB").resize((1, 1)).getpixel((0, 0)) == pytest.approx((255, 0, 0), abs=10)
            paths = [material["path"] for group in ("videos", "audios") for material in content["materials"][group]]
            assert len(paths) == 5
            assert all(path.startswith(assets_dir) for path in paths)
            assert {f"{name}/assets/{path.removeprefix(assets_dir)}" for path in paths} <= names
            assert f"{name}/draft_meta_info.json" in names
            assert {f"{name}/draft_info.json", f"{name}/draft_content.json"} & names == {f"{name}/{content_name}"}
            assert stored.read_bytes() == original
            status = await service.status("demo", timeline_id, narration="with_narration")
            assert (status.status, status.version) == (ArtifactStatus.CURRENT, 1)
        finally:
            shutil.rmtree(package.parent)


async def test_export_is_refused_on_blocking_issues_and_unavailable_narration_variant(tmp_path: Path) -> None:
    pm, project_path = setup_project(tmp_path, narration_delivery="post_production")
    timeline_id = await edited_timeline(pm)
    service = TimelineJianyingDraftService(pm)

    with pytest.raises(JianyingDraftError) as variant_refused:
        await service.check("demo", timeline_id, narration="with_narration")
    assert variant_refused.value.code == "jianying_draft_narration_unavailable"

    script_path = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["segments"].append(narration_segment("E1S03", "还没有视频"))
    write_json(script_path, script)
    blocked_id = (
        await EditTimelineService(pm).create_from_script("demo", episode=1, name="新版", author=CREATOR)
    ).timeline.id

    with pytest.raises(JianyingDraftError) as blocked:
        await service.render("demo", blocked_id, narration="without_narration")
    assert blocked.value.code == "jianying_draft_blocked"
    assert [(issue["code"], issue["unit_id"]) for issue in blocked.value.params["issues"]] == [
        ("video_missing", "E1S03")
    ]
    assert not (project_path / "renders" / "episode_1" / blocked_id).exists()


def _transitions(content: dict[str, Any]) -> list[tuple[int, int, str, int, bool, str]]:
    """主视频轨上挂了转场的段：(段序号, 段起点, 转场名, 时长, 是否重叠, 效果 ID)。"""
    transitions = _materials(content, "transitions")
    rows = []
    for index, segment in enumerate(_track(content, "video")["segments"]):
        for ref in segment["extra_material_refs"]:
            if ref in transitions:
                material = transitions[ref]
                rows.append(
                    (
                        index,
                        segment["target_timerange"]["start"],
                        material["name"],
                        material["duration"],
                        material["is_overlap"],
                        material["effect_id"],
                    )
                )
    return rows


async def test_transitions_hang_on_the_last_segment_of_the_previous_clip(tmp_path: Path) -> None:
    pm, project_path = setup_project(tmp_path)
    timeline_id = await edited_timeline(pm)
    service = TimelineJianyingDraftService(pm)
    editor = EditTimelineService(pm)
    await editor.edit(
        "demo",
        timeline_id,
        base_revision=2,
        summary="加转场",
        operations=[
            SetTransition(op="set_transition", clip="c1", transition=TransitionSpec(type="push_left", duration=0.4))
        ],
        author=CREATOR,
    )

    with_hold = await service.render("demo", timeline_id, narration="without_narration")

    assert with_hold.duration == 3.0
    content = _draft_content(project_path / with_hold.artifact_path)
    assert _transitions(content) == [(1, 1_000_000, "向左", 400_000, False, JianyingTransition.向左.value.effect_id)]

    await editor.edit(
        "demo",
        timeline_id,
        base_revision=3,
        summary="去掉定格，改为叠化",
        operations=[
            SetHold(op="set_hold", clip="c1", hold=0),
            SetTransition(op="set_transition", clip="c1", transition=TransitionSpec(type="dissolve", duration=0.6)),
        ],
        author=CREATOR,
    )

    without_hold = await service.render("demo", timeline_id, narration="without_narration")

    content = _draft_content(project_path / without_hold.artifact_path)
    assert _transitions(content) == [(0, 0, "叠化", 600_000, True, JianyingTransition.叠化.value.effect_id)]
    assert [_timing(segment) for segment in _track(content, "video")["segments"]] == [
        (0, 1_000_000),
        (1_000_000, 1_500_000),
    ]


async def test_bgm_track_maps_placement_trim_gain_volume_and_fades_and_cuts_at_the_timeline_end(
    tmp_path: Path,
) -> None:
    pm, project_path = setup_project(tmp_path)
    track = await BgmLibraryService(pm).upload("demo", filename="主题曲.wav", content=wav_bytes(2.0, tone_hz=330))
    timeline_id = await edited_timeline(pm)
    revision = EditTimelineStore(pm, "demo").find(timeline_id).latest.number
    material_id = find_bgm_material(project_path, track.id).id
    await EditTimelineService(pm).edit(
        "demo",
        timeline_id,
        base_revision=revision,
        summary="加 BGM",
        operations=[
            AddAudio(
                op="add_audio",
                role="music",
                material_id=material_id,
                start=0,
                trim=TrimSpec(source_in=0.2, source_out=1.2),
                volume=0.5,
                fade_in=0.3,
                fade_out=0.2,
            ),
            AddAudio(
                op="add_audio",
                role="music",
                material_id=material_id,
                start=1.5,
                fade_in=0.5,
            ),
        ],
        author=CREATOR,
    )

    result = await TimelineJianyingDraftService(pm).render("demo", timeline_id, narration="without_narration")

    assert result.duration == 3.0
    content = _draft_content(project_path / result.artifact_path)
    segments = _track(content, "audio", "BGM")["segments"]
    audios = _materials(content, "audios")
    fades = _materials(content, "audio_fades")
    assert [
        (
            _timing(segment),
            (segment["source_timerange"]["start"], segment["source_timerange"]["duration"]),
            segment["volume"],
            audios[segment["material_id"]]["path"],
        )
        for segment in segments
    ] == [
        (
            (0, 1_000_000),
            (200_000, 1_000_000),
            pytest.approx(0.5 * track.gain),
            f"{PLACEHOLDER}{Path(track.file).name}",
        ),
        (
            (1_500_000, 1_500_000),
            (0, 1_500_000),
            pytest.approx(0.25 * track.gain),
            f"{PLACEHOLDER}{Path(track.file).name}",
        ),
    ]
    assert [
        next(
            (fades[ref]["fade_in_duration"], fades[ref]["fade_out_duration"])
            for ref in segment["extra_material_refs"]
            if ref in fades
        )
        for segment in segments
    ] == [(300_000, 200_000), (500_000, 1_000_000)]


def test_fast_probe_matches_pymediainfo_across_real_video_image_and_audio_formats(tmp_path: Path) -> None:
    """快速头探测对真实 MP4（CFR/VFR/音尾/音频在前）、静图（PNG/JPEG+EXIF）和音频（WAV/M4A/FLAC）与 pymediainfo 逐字段一致，旋转 MP4 自动回退。"""
    cfr = tmp_path / "cfr.mp4"
    make_test_video(cfr, duration_sec=2, fps=10)
    tail = tmp_path / "tail.mp4"
    make_test_video_with_audio_tail(tail, video_duration_sec=1, audio_duration_sec=1.5)
    vfr = tmp_path / "vfr.mp4"
    run_bundled_ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=128x72:rate=30:duration=2",
        "-vf",
        r"select=if(lt(t\,1)\,not(mod(n\,2))\,not(mod(n\,5)))",
        "-fps_mode",
        "vfr",
        "-c:v",
        "libx264",
        str(vfr),
    )
    audio_first = tmp_path / "audio_first.mp4"
    run_bundled_ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=stereo",
        "-f",
        "lavfi",
        "-i",
        "color=black:s=320x180:d=1.333:r=30000/1001",
        "-map",
        "0:a",
        "-map",
        "1:v",
        "-shortest",
        "-c:a",
        "aac",
        "-c:v",
        "libx264",
        str(audio_first),
    )
    png = tmp_path / "frame.png"
    Image.new("RGB", (128, 72), "red").save(png)
    jpg = tmp_path / "photo_exif.jpg"
    im = Image.new("RGB", (120, 80), "blue")
    exif = im.getexif()
    exif[0x0112] = 6
    im.save(jpg, exif=exif)

    for path in (cfr, tail, vfr, audio_first, png, jpg):
        fast = probe_video_media(path)
        assert fast is not None, f"expected fast probe for {path.name}"
        ref = VideoMaterial(str(path))
        assert (fast.material_type, fast.width, fast.height, fast.duration_us) == (
            ref.material_type,
            ref.width,
            ref.height,
            ref.duration,
        )

    # 旋转 MP4（tkhd 含 90° 变换矩阵）须回退到 pymediainfo，并经 write_jianying_draft 产出一致字段。
    rot_bytes = bytearray(cfr.read_bytes())
    tkhd_idx = rot_bytes.find(b"tkhd")
    assert tkhd_idx != -1
    body = tkhd_idx + 4
    base = 24 if rot_bytes[body] == 0 else 36
    rot_bytes[body + base + 16 : body + base + 52] = struct.pack(">9i", 0, 0x10000, 0, -0x10000, 0, 0, 0, 0, 0x40000000)
    rotated = tmp_path / "versions" / "videos" / "rotated.mp4"
    rotated.parent.mkdir(parents=True)
    rotated.write_bytes(rot_bytes)
    assert probe_video_media(rotated) is None

    wav = tmp_path / "versions" / "audio" / "n1.wav"
    wav.parent.mkdir(parents=True)
    wav.write_bytes(wav_bytes(1.234))
    m4a = tmp_path / "n1.m4a"
    run_bundled_ffmpeg("-i", str(wav), "-c:a", "aac", str(m4a))
    flac = tmp_path / "n1.flac"
    run_bundled_ffmpeg("-i", str(wav), "-c:a", "flac", str(flac))
    mp3 = tmp_path / "n1.mp3"
    run_bundled_ffmpeg("-i", str(wav), "-c:a", "libmp3lame", str(mp3))

    for path in (wav, m4a, flac):
        fast_audio = probe_audio_media(path)
        assert fast_audio is not None, f"expected fast audio probe for {path.name}"
        assert fast_audio.duration_us == AudioMaterial(str(path)).duration
    assert probe_audio_media(mp3) is None

    # 端到端验证：旋转 MP4（回退）+ WAV（快路径）写入剪映草稿并验收，且字段与 pymediainfo 一致。
    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "rotated_draft.zip"
    write_jianying_draft(
        DraftPlacement(
            duration_us=1_000_000,
            clips=(PlacedClip("c1", "E1S01", "versions/videos/rotated.mp4", 0, 0, 1_000_000, 1.0, 0),),
            narrations=(PlacedNarration("c1", "versions/audio/n1.wav", 0, 1_000_000),),
            subtitles=(),
        ),
        project_dir=tmp_path,
        width=1080,
        height=1920,
        hold_frames={},
        with_narration_track=True,
        output=out,
        workspace=ws,
    )
    verify_jianying_draft(out, project_dir=tmp_path, expected_duration_us=1_000_000)
    content = _draft_content(out)
    ref_rot = VideoMaterial(str(rotated))
    mat_v = content["materials"]["videos"][0]
    assert (mat_v["type"], mat_v["width"], mat_v["height"], mat_v["duration"]) == (
        ref_rot.material_type,
        ref_rot.width,
        ref_rot.height,
        ref_rot.duration,
    )


async def test_parallel_hold_frame_extraction_bounds_concurrency_and_cleans_up_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import server.services.presentation.timeline_jianying_draft as draft_mod

    proj = tmp_path / "proj"
    (proj / "versions" / "videos").mkdir(parents=True)
    src = proj / "versions" / "videos" / "clip.mp4"
    make_test_video(src, duration_sec=2, fps=10)
    clips = tuple(
        PlacedClip(f"c{i}", f"E1S{i:02d}", "versions/videos/clip.mp4", i * 1_500_000, 0, 1_000_000, 1.0, 500_000)
        for i in range(6)
    )
    placement = DraftPlacement(duration_us=9_000_000, clips=clips, narrations=(), subtitles=())
    job = JianyingDraftJob(
        project_dir=proj,
        episode=1,
        key=ArtifactKey.episode_jianying_draft(1, "tl-12345678", "without_narration"),
        artifact_path="renders/episode_1/tl-12345678/jianying_draft.without_narration.zip",
        basis=ArtifactBasis.build("test", kind_version=1, inputs={"v": 1}),
        timeline_id="tl-12345678",
        revision=1,
        narration="without_narration",
        placement=placement,
        canvas=(1080, 1920),
        warnings=(),
    )

    # 1. 验证并发上限受 Semaphore(min(cpu_count, 4)) 约束且多帧确实并行。
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    sample_png_path = tmp_path / "sample.png"
    Image.new("RGB", (64, 64), "red").save(sample_png_path)
    sample_png = sample_png_path.read_bytes()
    active = 0
    max_active = 0

    async def fake_extract(video: Path, output: Path, _end_sec: float) -> Path | None:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.03)
            await asyncio.to_thread(output.write_bytes, sample_png)
            return output
        finally:
            active -= 1

    monkeypatch.setattr(draft_mod, "extract_video_frame_before", fake_extract)
    ws = tmp_path / "ws_ok"
    ws.mkdir()
    out = tmp_path / "ok.zip"
    await job.render(out, ws)
    assert max_active == 2
    verify_jianying_draft(out, project_dir=proj, expected_duration_us=9_000_000)

    # 2. 任一定格帧失败时直接抛 JianyingDraftError（非 ExceptionGroup）并取消其余在途任务。
    cancelled_siblings = 0

    async def failing_extract(video: Path, output: Path, _end_sec: float) -> Path | None:
        nonlocal cancelled_siblings
        if output.stem == "c0":
            return None
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled_siblings += 1
            raise
        return output

    monkeypatch.setattr(draft_mod, "extract_video_frame_before", failing_extract)
    ws_fail = tmp_path / "ws_fail"
    ws_fail.mkdir()
    with pytest.raises(JianyingDraftError) as exc_info:
        await job.render(tmp_path / "fail.zip", ws_fail)
    assert exc_info.value.code == "jianying_draft_hold_frame_unavailable"
    assert cancelled_siblings >= 1
