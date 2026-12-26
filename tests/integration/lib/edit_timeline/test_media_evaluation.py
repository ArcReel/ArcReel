from unittest.mock import Mock

import pytest

from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.edit_timeline import RevisionAuthor
from lib.edit_timeline.operations import SetTrim, TrimSpec
from lib.infra.api_errors import ApiError
from server.http.auth import CurrentUserInfo
from server.routers.projects.edit_timelines import TrimRescueBody, trim_rescue
from server.routers.projects.versions import shot_evaluations
from tests.fakes import use_project_manager


@pytest.mark.parametrize("dismiss_fails", [False, True])
async def test_trim_rescue_preserves_source_and_existing_in_point(
    pm, service, install_video, monkeypatch, dismiss_fails
):
    use_project_manager(monkeypatch, pm)
    install_video("E1U1", 5.0)
    vm = VersionManager(pm.get_project_path("demo"))
    target = ("reference_videos", "E1U1", 1)
    vm.set_evaluation(
        *target,
        MediaEvaluationRecord(
            verdict="trim_recoverable", score=3, confidence=0.95, tags=("tail_decay",), recommended_out_sec=4
        ),
    )
    author = RevisionAuthor(kind="creator", user_id="user")
    timeline = await service.create_from_script("demo", episode=1, name="rough cut", author=author)
    tid = timeline.timeline.id
    await service.edit(
        "demo",
        tid,
        base_revision=1,
        summary="trim head",
        operations=[SetTrim(op="set_trim", clip="c1", trim=TrimSpec(source_in=1, source_out=5))],
        author=author,
    )
    assert set(shot_evaluations("demo", 1)) == {"E1U1"}
    user = CurrentUserInfo(id="user", sub="user")
    body = TrimRescueBody(resource_type="reference_videos", resource_id="E1U1", version=1, base_revision=1)
    with pytest.raises(ApiError):
        await trim_rescue("demo", tid, body, service, user)
    assert shot_evaluations("demo", 1)
    if dismiss_fails:
        monkeypatch.setattr(VersionManager, "dismiss_evaluation", Mock(side_effect=OSError("disk full")))
    await trim_rescue("demo", tid, body.model_copy(update={"base_revision": 2}), service, user)
    current = await service.read("demo", tid)
    clip = current.clips[0]
    assert clip.trim
    assert (clip.trim.source_in, clip.trim.source_out) == (1, 4)
    assert clip.source_duration == 5
    assert (await service.read("demo", tid, revision=2)).clips[0].duration == 4
    assert bool(shot_evaluations("demo", 1)) is dismiss_fails
