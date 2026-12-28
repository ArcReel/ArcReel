import pytest

from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.edit_timeline import RevisionAuthor
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.operations import SetTrim, SplitClip, TrimSpec
from lib.infra.api_errors import ApiError
from lib.telemetry.client import telemetry
from server.http.auth import CurrentUserInfo
from server.routers.projects.edit_timelines import edit_timeline, edit_timeline_api_error
from server.routers.projects.versions import shot_evaluations
from server.services.presentation.edit_timelines import EditTimelineBody
from tests.fakes import use_project_manager


async def test_trim_rescue_preserves_source_and_existing_in_point(
    pm, service, install_video, monkeypatch, bound_db_factory
):
    use_project_manager(monkeypatch, pm)
    events = []
    monkeypatch.setattr(telemetry, "media_evaluation", lambda **event: events.append(event))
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
    assert set(await shot_evaluations("demo", 1)) == {"E1U1"}
    user = CurrentUserInfo(id="user", sub="user")
    body = EditTimelineBody(
        base_revision=1,
        summary="trim to recommendation",
        operations=[
            SetTrim(
                op="set_trim",
                clip="c1",
                expected_video_version=1,
                use_recommended_out=True,
                trim=TrimSpec(source_in=1, source_out=4),
            )
        ],
    )
    with pytest.raises(ApiError) as caught:
        await edit_timeline("demo", tid, body, service, user)
    assert caught.value.status_code == 409
    assert not events
    assert await shot_evaluations("demo", 1)
    await edit_timeline("demo", tid, body.model_copy(update={"base_revision": 2}), service, user)
    assert events == [{"trim_rescue_applied": True}]
    current = await service.read("demo", tid)
    clip = current.clips[0]
    assert clip.trim
    assert (clip.trim.source_in, clip.trim.source_out) == (1, 4)
    assert clip.source_duration == 5
    assert (await service.read("demo", tid, revision=2)).clips[0].duration == 4
    assert await shot_evaluations("demo", 1)
    assert clip.video_resource_type == "reference_videos"
    assert clip.video_version == 1
    assert not vm.get_evaluation(*target).dismissed


@pytest.mark.parametrize(
    ("version", "start", "out", "dismiss", "code"),
    [
        (2, 0, 4, False, "video_version_conflict"),
        (1, 0, 3.5, False, "recommendation_conflict"),
        (1, 0.2, 4, False, "recommendation_conflict"),
        (1, 0, 4, True, "recommendation_conflict"),
    ],
)
async def test_guarded_operations_reject_stale_edits(pm, service, install_video, version, start, out, dismiss, code):
    install_video("E1U1", 5)
    author = RevisionAuthor(kind="creator", user_id="user")
    tid = (await service.create_from_script("demo", episode=1, name="draft", author=author)).timeline.id
    vm = VersionManager(pm.get_project_path("demo"))
    vm.put_evaluation_once(
        "reference_videos",
        "E1U1",
        1,
        MediaEvaluationRecord(
            verdict="trim_recoverable",
            score=3,
            confidence=1,
            tags=("tail_decay",),
            recommended_out_sec=4,
            dismissed=dismiss,
        ),
    )
    operations = [
        SetTrim(
            op="set_trim",
            clip="c1",
            expected_video_version=version,
            use_recommended_out=True,
            trim=TrimSpec(source_in=start, source_out=out),
        )
    ]
    if version == 2:
        operations.append(SplitClip(op="split", clip="c1", expected_video_version=2, source_at=1))
    for operation in operations:
        with pytest.raises(EditTimelineError) as caught:
            await service.edit("demo", tid, base_revision=1, summary="trim", operations=[operation], author=author)
        error = edit_timeline_api_error(caught.value)
        assert error.status_code == 409
        assert error.key == code
        assert error.params["action"] == "reread_timeline"
    assert (await service.read("demo", tid)).revision == 1


@pytest.mark.parametrize("cut", [4, 4.5])
async def test_trim_rescue_rejects_split_tail_without_partial_edits(pm, service, install_video, monkeypatch, cut):
    use_project_manager(monkeypatch, pm)
    install_video("E1U1", 5)
    VersionManager(pm.get_project_path("demo")).set_evaluation(
        "reference_videos",
        "E1U1",
        1,
        MediaEvaluationRecord(
            verdict="trim_recoverable", score=3, confidence=1, tags=("tail_decay",), recommended_out_sec=4
        ),
    )
    author = RevisionAuthor(kind="creator", user_id="user")
    tid = (await service.create_from_script("demo", episode=1, name="draft", author=author)).timeline.id
    await service.edit(
        "demo",
        tid,
        base_revision=1,
        summary="split",
        author=author,
        operations=[SplitClip(op="split", clip="c1", source_at=cut)],
    )
    before = (await service.read("demo", tid)).clips
    head, tail = before[:2]
    with pytest.raises(EditTimelineError) as caught:
        await service.edit(
            "demo",
            tid,
            base_revision=2,
            summary="trim split tail",
            author=author,
            operations=[
                SetTrim(op="set_trim", clip=head.id, trim=TrimSpec(source_in=1, source_out=cut)),
                SetTrim(
                    op="set_trim",
                    clip=tail.id,
                    expected_video_version=1,
                    use_recommended_out=True,
                    trim=TrimSpec(source_in=cut, source_out=4),
                ),
            ],
        )
    assert caught.value.code == "recommendation_conflict"
    current = await service.read("demo", tid)
    assert current.revision == 2
    assert current.clips == before
