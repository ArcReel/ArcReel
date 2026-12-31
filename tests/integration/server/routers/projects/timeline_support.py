from pathlib import Path

from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.edit_timeline.operations import SetVolume
from lib.project.project_manager import ProjectManager
from tests.factories import install_current_video, make_test_clip


def install_timeline_videos(
    projects: ProjectManager, tmp_path: Path, units: tuple[str, ...] = ("E1U1", "E1U2")
) -> None:
    for unit_id in units:
        source = tmp_path / "media" / f"{unit_id}.mp4"
        make_test_clip(source, size="160x90", fps=30, seconds=0.5, tone=True)
        install_current_video(projects.get_project_path("demo"), "reference_videos", unit_id, source)


async def create_timeline_from_script(projects: ProjectManager) -> str:
    readout = await EditTimelineService(projects).create_from_script(
        "demo", episode=1, name="完整版", author=RevisionAuthor(kind="arcreel_agent")
    )
    return readout.timeline.id


async def lower_clip_volume(projects: ProjectManager, timeline_id: str) -> None:
    await EditTimelineService(projects).edit(
        "demo",
        timeline_id,
        base_revision=1,
        summary="降低原声音量",
        operations=[SetVolume(op="set_volume", clip="c1", volume=0.6)],
        author=RevisionAuthor(kind="arcreel_agent"),
    )
