"""由剪辑时间线生成剪映草稿：字段级映射、下载时代入本机目录与剪映版本、产物时效、登记版本与导出前阻断。"""

import json
import shutil
import zipfile
from pathlib import Path
from typing import Any, Literal

import pytest
from PIL import Image
from pyJianYingDraft import TransitionType as JianyingTransition

from lib.artifacts.artifact_manifest import (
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
from lib.jianying_draft.archive import write_jianying_draft
from lib.jianying_draft.errors import JianyingDraftError
from lib.jianying_draft.placement import DraftPlacement
from lib.material.materials import find_bgm_material
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from tests.factories import run_bundled_ffmpeg, wav_bytes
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


async def test_download_substitutes_local_draft_directory_and_jianying_version(tmp_path: Path) -> None:
    pm, project_path = setup_project(tmp_path)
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


@pytest.mark.parametrize("jianying_version", ["5", "6"])
async def test_downloaded_draft_carries_home_card_duration_and_opening_frame(
    tmp_path: Path, jianying_version: Literal["5", "6"]
) -> None:
    """剪映首页在草稿打开前只读 ``tm_duration`` 与同目录的 ``draft_cover.jpg``。"""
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
    pm, _ = setup_project(tmp_path, first_video=first_video)
    timeline_id = await edited_timeline(pm)
    service = TimelineJianyingDraftService(pm)
    await service.render("demo", timeline_id, narration="with_narration")

    package, name = await service.package_download(
        "demo",
        timeline_id,
        directory=tmp_path,
        narration="with_narration",
        draft_root="/drafts",
        jianying_version=jianying_version,
    )

    with zipfile.ZipFile(package) as archive:
        assert json.loads(archive.read(f"{name}/draft_meta_info.json"))["tm_duration"] == 3_000_000
        with archive.open(f"{name}/draft_cover.jpg") as file, Image.open(file) as cover:
            assert cover.format == "JPEG"
            assert cover.convert("RGB").resize((1, 1)).getpixel((0, 0)) == pytest.approx((255, 0, 0), abs=10)
