"""Compatibility and full delivery with version-locked materials."""

import asyncio
import json
import math
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from lib.bgm.service import BgmLibraryService
from lib.edit_timeline import EditTimelineError, EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import TimelineOperationAdapter
from lib.edit_timeline.store import document_relpath
from lib.final_cut.service import FinalCutService
from lib.infra.ffmpeg import ffmpeg_executable
from lib.material.materials import (
    create_project_material_from_file,
    find_bgm_material,
)
from lib.project.project_manager import ProjectManager
from server.services.presentation.timeline_jianying_draft import TimelineJianyingDraftService
from server.services.presentation.timeline_preview import TimelinePreviewService
from tests.factories import make_test_clip, wav_bytes
from tests.integration.server.services.presentation.timeline_render_support import setup_project

AUTHOR = RevisionAuthor(kind="arcreel_agent")


@pytest.mark.usefixtures("bound_db_factory")
async def test_oversized_still_duration_rejects_edit(pm: ProjectManager, service: EditTimelineService, tmp_path: Path):
    timeline = (await service.create_from_script("demo", episode=1, name="mix", author=AUTHOR)).timeline.id
    image = tmp_path / "still.png"
    Image.new("RGB", (64, 48), "red").save(image)
    still = await create_project_material_from_file(pm.get_project_path("demo"), image)
    op = TimelineOperationAdapter.validate_python(
        {"op": "insert", "material_id": still.id, "after": None, "duration": 1e308}
    )

    with pytest.raises(EditTimelineError) as raised:
        await service.edit("demo", timeline, base_revision=1, summary="insert", operations=[op], author=AUTHOR)
    assert raised.value.code == "operation_invalid"
    assert raised.value.params["field"] == "duration"
    assert (await service.read("demo", timeline)).revision == 1


async def test_v2_current_and_history_upgrade_without_rewriting_snapshots(
    pm: ProjectManager, service: EditTimelineService
):
    root = pm.get_project_path("demo")
    song = await BgmLibraryService(pm).upload("demo", filename="theme.wav", content=wav_bytes(2, tone_hz=440))
    material = find_bgm_material(root, song.id)
    timeline = (await service.create_from_script("demo", episode=1, name="old", author=AUTHOR)).timeline.id
    path = root / document_relpath(1, timeline)
    doc = json.loads(path.read_bytes())
    doc["schema_version"] = 2
    doc.pop("next_audio_number")
    doc["next_bgm_number"] = 3
    content = doc["latest"]["content"]
    for clip in content["clips"]:
        clip["unit_id"] = clip.pop("source")["unit_id"]
    content.pop("audio_clips")
    content["bgm"] = [
        {"id": f"b{i}", "bgm_id": key, "start_us": (i - 1) * 1_000_000, "in_us": 0, "out_us": 1_000_000}
        for i, key in enumerate((song.id, "bgm-00000000"), 1)
    ]
    path.write_text(json.dumps(doc))
    snapshot = root / "revisions" / "timeline" / timeline / "1.json"
    snapshot.write_text(json.dumps(content))
    before = snapshot.read_bytes()
    view = await service.read("demo", timeline)
    assert [(a.id, a.material_id, a.role, a.status) for a in view.audio_clips] == [
        ("b1", material.id, "music", "ready"),
        ("b2", "bgm-00000000", "music", "missing"),
    ]
    assert json.loads(path.read_bytes()) == doc
    await service.edit(
        "demo",
        timeline,
        base_revision=1,
        summary="remove gap",
        operations=[TimelineOperationAdapter.validate_python({"op": "delete_audio", "clip": "b2"})],
        author=AUTHOR,
    )
    saved = json.loads(path.read_bytes())
    assert saved["schema_version"] == 3
    assert "bgm" not in saved["latest"]["content"]
    assert saved["latest"]["content"]["clips"][0]["source"] == {"kind": "shot", "unit_id": "E1U1"}
    await service.restore("demo", timeline, revision=1, base_revision=2, author=AUTHOR)
    restored = await service.read("demo", timeline)
    assert (restored.clips, restored.audio_clips) == (view.clips, view.audio_clips)
    assert snapshot.read_bytes() == before


@pytest.mark.usefixtures("bound_db_factory")
async def test_stills_videos_and_concurrent_audio_share_preview_mp4_and_draft(tmp_path: Path):
    pm, root = setup_project(tmp_path)
    from lib.artifacts.sqlite_history import SQLiteHistory

    SQLiteHistory(root).create(SQLiteHistory.read_exchange(root / "versions" / "versions.json"))
    service = EditTimelineService(pm)
    timeline = (await service.create_from_script("demo", episode=1, name="mix", author=AUTHOR)).timeline.id
    Image.new("RGB", (64, 48), "red").save(tmp_path / "still.png")
    still = await create_project_material_from_file(root, tmp_path / "still.png")
    videos = []
    for tone in (True, False):
        path = tmp_path / f"{tone}.mp4"
        make_test_clip(path, size="96x64", fps=24, seconds=1, tone=tone)
        videos.append(await create_project_material_from_file(root, path))

    async def _audio(name: str, data: bytes):
        path = tmp_path / name
        path.write_bytes(data)
        return await create_project_material_from_file(root, path, name=path.stem)

    music = await _audio("song.wav", wav_bytes(2, tone_hz=330))
    click = await _audio("click.wav", wav_bytes(0.2, tone_hz=550))
    ambience = await _audio("room.wav", wav_bytes(2, tone_hz=710))
    voiceover = await _audio("voice.wav", wav_bytes(2, tone_hz=890))
    tracks = {"music": music, "sfx": click, "ambience": ambience, "voiceover": voiceover}
    ops = [
        {"op": "insert", "material_id": still.id, "after": "c2"},
        {"op": "insert", "material_id": still.id, "after": "c3", "duration": 0.4},
        {"op": "set_trim", "clip": "c3", "trim": {"source_in": 0, "source_out": 0.6}},
        *[
            {
                "op": "insert",
                "material_id": item.id,
                "after": f"c{i + 4}",
                "trim": {"source_in": 0.1, "source_out": 0.6},
            }
            for i, item in enumerate(videos)
        ],
        *[{"op": "add_audio", "material_id": item.id, "role": role, "start": 0.123} for role, item in tracks.items()],
    ]
    await service.edit(
        "demo",
        timeline,
        base_revision=1,
        author=AUTHOR,
        summary="mix",
        operations=[TimelineOperationAdapter.validate_python(op) for op in ops],
    )
    view = await service.read("demo", timeline)
    assert [(c.id, c.duration, c.carries_narration) for c in view.clips[2:]] == [
        ("c3", 0.6, False),
        ("c4", 0.4, False),
        ("c5", 0.5, False),
        ("c6", 0.5, False),
    ]
    assert [a.lane for a in view.audio_clips] == [0, 1, 2, 3]
    schedule = (await TimelinePreviewService(pm).media("demo", timeline)).schedule
    assert schedule.duration_us == 5_500_000
    assert [c.volume for c in schedule.clips[2:]] == [0, 0, 1, 0]
    assert [a.volume for a in schedule.audio_clips[1:]] == [1, 1, 1]
    assert music.loudness_lufs is not None
    assert schedule.audio_clips[0].volume == pytest.approx(0.25 * 10 ** (round(-16 - music.loudness_lufs, 2) / 20))
    assert schedule.audio_clips[1].duration_us == 200_000
    mp4 = await FinalCutService(pm).render("demo", timeline, narration="without_narration", subtitles="no_subtitles")
    assert mp4.acceptance.video_duration == pytest.approx(view.duration, abs=0.05)
    assert mp4.acceptance.audio_duration == pytest.approx(view.duration, abs=0.05)
    await asyncio.to_thread(_check_decoded_media, root / mp4.artifact_path)
    draft = await TimelineJianyingDraftService(pm).render("demo", timeline, narration="without_narration")
    with zipfile.ZipFile(root / draft.artifact_path) as z:
        data = json.loads(z.read("draft/draft_content.json"))
        assert all(f"assets/{Path(m.relative_path).name}" in z.namelist() for m in [still, *videos, *tracks.values()])
    main = next(t["segments"] for t in data["tracks"] if t["type"] == "video")
    assert [s["target_timerange"] for s in main] == [
        {"start": c.start_us, "duration": c.source_duration_us} for c in schedule.clips
    ]
    audio_tracks = [t for t in data["tracks"] if t["type"] == "audio"]
    assert [t["name"] for t in audio_tracks] == ["BGM", "音效", "环境音", "外部配音"]
    sounds = [t["segments"] for t in audio_tracks]
    for (segment,), sound in zip(sounds, schedule.audio_clips, strict=True):
        assert segment["target_timerange"] == {"start": sound.start_us, "duration": sound.duration_us}
        assert segment["volume"] == pytest.approx(sound.volume)

    # The same short, unmeasurable clip can still serve as music with unity gain.
    await service.edit(
        "demo",
        timeline,
        base_revision=2,
        author=AUTHOR,
        summary="reuse",
        operations=[
            TimelineOperationAdapter.validate_python(
                {"op": "add_audio", "role": "music", "start": 0.123, "material_id": click.id}
            )
        ],
    )
    assert click.loudness_lufs is None
    mixed = (await TimelinePreviewService(pm).media("demo", timeline)).schedule
    assert len(mixed.audio_clips) == 5
    assert mixed.audio_clips[-1].volume == 0.25


def _check_decoded_media(path: Path) -> None:
    # Decode the actual MP4. Distinct tones let us detect a dropped lane even if
    # the remaining streams still produce the correct duration and peak level.
    pcm = subprocess.run(
        [ffmpeg_executable(), "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    samples = struct.unpack(f"<{len(pcm) // 4}f", pcm)

    def strength(hz: int, at: float) -> float:
        window = samples[round(at * 8000) : round(at * 8000) + 800]
        return abs(
            sum(
                value * complex(math.cos(2 * math.pi * hz * i / 8000), math.sin(2 * math.pi * hz * i / 8000))
                for i, value in enumerate(window)
            )
        ) / len(window)

    assert min(strength(hz, 0.18) for hz in (330, 550, 710, 890)) > 0.001
    assert strength(550, 0.4) < strength(550, 0.18) / 10
    frame = subprocess.run(
        [
            ffmpeg_executable(),
            "-nostdin",
            "-ss",
            "3.7",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "crop=2:2",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    red, green, blue = frame[:3]
    assert red > 200
    assert green < 30
    assert blue < 30
