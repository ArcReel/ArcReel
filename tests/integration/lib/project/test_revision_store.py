from pathlib import Path

import pytest

from lib.project.revision_store import Revision, RevisionAuthor, RevisionStore


def test_script_and_timeline_round_trip_independently_of_current_content(tmp_path: Path):
    script = RevisionStore(tmp_path, "script", "ep1")
    timeline = RevisionStore(tmp_path, "timeline", "ep1")
    assert script.history() == ()
    with pytest.raises(KeyError):
        script.read(1)
    assert not (tmp_path / "revisions").exists()
    body = tmp_path / "script.json"
    body.write_text('{"shots":[]}', encoding="utf-8")
    author = RevisionAuthor(kind="arcreel_agent", user_id="writer")
    script.append({"shots": [{"id": 7, "line": "出发"}]}, author=author, summary="补对白", changed_ids=[7])
    timeline.append(
        {"clips": [{"id": "c1", "shot": 7}]},
        author=RevisionAuthor(kind="external_agent"),
        summary="剪入",
        changed_ids=["c1"],
    )

    saved = RevisionStore(tmp_path, "script", "ep1").read(1)
    assert saved.content == {"shots": [{"id": 7, "line": "出发"}]}
    assert (saved.author, saved.summary, saved.changed_ids) == (author, "补对白", (7,))
    assert timeline.read(1).content == {"clips": [{"id": "c1", "shot": 7}]}
    assert body.read_text(encoding="utf-8") == '{"shots":[]}'


def test_retention_preserves_real_numbers_across_restore_and_task_lifetimes(tmp_path: Path):
    store = RevisionStore(tmp_path, "timeline", "ep1_tl-12345678")
    author = RevisionAuthor(kind="creator")
    store.import_revision(
        Revision(
            number=5,
            content={"clips": []},
            author=author,
            summary="初剪",
            changed_ids=(),
            created_at="2026-01-02T00:00:00Z",
        )
    )

    def edit(frame: int):
        return store.append(
            {"clips": [{"id": "c1", "in": frame}]}, author=author, summary="调整入点", changed_ids=["c1"]
        )

    edit(6)
    edit(7)
    edit(8)
    store.pin(8, "render-a")
    store.pin(8, "render-b")
    store.append(store.read(6).content, restored_from=6, author=author, summary="恢复初始入点", changed_ids=["c1"])
    for frame in range(10, 210):
        edit(frame)

    reopened = RevisionStore(tmp_path, "timeline", "ep1_tl-12345678")
    assert [r.number for r in reopened.history()] == [5, 6, 8, *range(10, 210)]
    assert reopened.read(5).created_at == "2026-01-02T00:00:00Z"
    with pytest.raises(KeyError):
        reopened.read(7)
    reopened.release(8, "render-a")
    assert reopened.read(8).content == {"clips": [{"id": "c1", "in": 8}]}
    reopened.release(8, "render-b")
    with pytest.raises(KeyError):
        reopened.read(8)
    restored = reopened.append(
        reopened.read(6).content, restored_from=6, author=author, summary="再恢复", changed_ids=["c1"]
    )
    assert (restored.number, restored.restored_from) == (210, 6)
    assert reopened.read(210).content == {"clips": [{"id": "c1", "in": 6}]}
    assert edit(211).number == 211
