"""迁移 runner：v0.40.0 (v22) 底线拒绝、幂等、错误隔离与过期备份清理。"""

import errno
import json
import os
import time
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.episode.episode_source_commands import read_whole_source
from lib.episode.episode_sources import whole_source_files
from lib.i18n import _ as translate_key
from lib.infra.api_errors import ConflictError
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    MIGRATION_FAILURE_FILENAME,
    UnsupportedProjectSchemaError,
    load_migration_verdict,
)
from lib.project.project_migration_guard import assert_project_migration_ok
from lib.project.project_migration_report import visible_migration_report
from lib.project.project_migrations.runner import (
    CURRENT_SCHEMA_VERSION,
    cleanup_stale_backups,
    migrate_project_dir,
    migrate_project_with_verdict,
    run_project_migrations,
)
from lib.project.project_schema import MIN_SUPPORTED_APP_VERSION, MIN_SUPPORTED_PROJECT_SCHEMA_VERSION
from lib.project.project_summary import ProjectSummaryService
from server.services.project.project_archive import (
    ARCHIVE_MANIFEST_NAME,
    ProjectArchiveService,
    ProjectArchiveValidationError,
)
from tests.integration.lib.project.project_migrations.migration_support import tmp_projects as tmp_projects
from tests.integration.lib.project.project_migrations.migration_support import write_project as _write_project
from tests.invariant_profiles import io_property_settings


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.mark.parametrize("raw_schema", [None, 0, 20, 21])
@pytest.mark.parametrize("with_manifest", [False, True], ids=["bare-zip", "export-envelope"])
def test_pre_v22_zip_archive_rejected_before_writing_any_file(
    tmp_path: Path, raw_schema: int | None, with_manifest: bool
):
    """离线保存的 < v22 ZIP 归档在解压/写入任何项目文件前被拒绝，并返回全语种 v0.40.0 升级指引。"""
    project_payload: dict[str, object] = {
        "title": "Offline Legacy",
        "content_mode": "narration",
        "episodes": [],
    }
    if raw_schema is not None:
        project_payload["schema_version"] = raw_schema
    archive_path = tmp_path / "offline-legacy.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        if with_manifest:
            zf.writestr(f"legacy/{ARCHIVE_MANIFEST_NAME}", json.dumps({"format_version": 2, "project_name": "legacy"}))
        zf.writestr("legacy/project.json", json.dumps(project_payload))
        zf.writestr("legacy/versions/versions.json", "{}")

    data_root = tmp_path / "data"
    pm = ProjectManager(data_root)
    with pytest.raises(ProjectArchiveValidationError) as excinfo:
        ProjectArchiveService(pm).import_project_archive(archive_path)

    assert excinfo.value.status_code == 400
    assert [err.key for err in excinfo.value.errors] == ["arch_project_schema_too_old"]
    expected_version = 0 if raw_schema is None else raw_schema
    assert excinfo.value.errors[0].params == {
        "version": expected_version,
        "min_version": MIN_SUPPORTED_PROJECT_SCHEMA_VERSION,
        "min_app_version": MIN_SUPPORTED_APP_VERSION,
    }
    for locale in ("zh", "en", "ru", "vi"):
        rendered = excinfo.value.errors[0].render(
            lambda key, *, _locale=locale, **kw: translate_key(key, locale=_locale, **kw)
        )
        assert MIN_SUPPORTED_APP_VERSION in rendered
        assert f"v{expected_version}" in rendered
        assert f"v{MIN_SUPPORTED_PROJECT_SCHEMA_VERSION}" in rendered
    assert pm.list_projects() == []
    assert not pm.projects_dir.exists() or list(pm.projects_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("name", "bad_schema"),
    [
        ("future", CURRENT_SCHEMA_VERSION + 1),
        ("numeric-string", str(CURRENT_SCHEMA_VERSION)),
        ("empty", ""),
        ("bool-true", True),
        ("bool-false", False),
    ],
)
def test_future_and_corrupt_schema_version_rejected_across_scanner_guard_summary_and_retry(
    tmp_projects: Path, name: str, bad_schema: object
):
    """未来版本与非整数/损坏 schema_version 在扫描、只读摘要、写守卫与重试中均只读拒绝且不写 .migration_failure.json。"""
    project_dir = _write_project(
        tmp_projects,
        name,
        {"schema_version": bad_schema, "name": name, "title": "Bad Schema", "episodes": []},
    )
    before = _snapshot_tree(project_dir)

    summary = run_project_migrations(tmp_projects)
    assert summary.failed == [name]
    assert summary.skipped == []
    assert summary.migrated == []
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert _snapshot_tree(project_dir) == before

    verdict = load_migration_verdict(project_dir)
    assert verdict is not None
    assert verdict.reason
    pm = ProjectManager(tmp_projects.parent)
    project_summary = ProjectSummaryService(pm).get_project_summary(name, currency="registered")
    assert project_summary.needs_repair is True
    assert project_summary.repair_reason == verdict.reason

    with pytest.raises(ConflictError) as conflict:
        assert_project_migration_ok(name, pm=pm)
    assert conflict.value.key == MIGRATION_FAILURE_CODE

    retry_verdict = migrate_project_with_verdict(project_dir)
    assert retry_verdict is not None
    assert retry_verdict.reason == verdict.reason
    assert not (project_dir / MIGRATION_FAILURE_FILENAME).exists()
    assert _snapshot_tree(project_dir) == before


@pytest.mark.parametrize("bad_schema", [21, CURRENT_SCHEMA_VERSION + 1, str(CURRENT_SCHEMA_VERSION)])
def test_project_manager_writes_refuse_incompatible_schema_without_touching_disk(
    tmp_projects: Path, bad_schema: object
):
    """ProjectManager 写入口在取锁和写盘前拒绝 < v22 / > 当前版本 / 损坏 schema_version，不留任何锁文件或目录改动。"""
    project_dir = _write_project(
        tmp_projects,
        "blocked",
        {"schema_version": bad_schema, "name": "blocked", "title": "Blocked", "episodes": []},
    )
    before = _snapshot_tree(project_dir)
    pm = ProjectManager(tmp_projects.parent)

    with pytest.raises(UnsupportedProjectSchemaError):
        pm.save_project("blocked", {"schema_version": CURRENT_SCHEMA_VERSION, "title": "Mutated"})
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.update_project("blocked", lambda project: project.update(title="Mutated"))
    with pytest.raises(UnsupportedProjectSchemaError):
        pm.save_script("blocked", {"episode": 1, "scenes": []}, "episode_1.json")
    with pytest.raises(UnsupportedProjectSchemaError), pm.locked_script("blocked", "episode_1.json"):
        pass

    assert _snapshot_tree(project_dir) == before
    assert not (project_dir / ".project.json.lock").exists()
    assert not (project_dir / "scripts").exists()


def test_structural_trash_restore_preserves_v21_snapshot_and_raises(tmp_projects: Path):
    """回收站记录内嵌 v21 结构快照时直接抛出 UnsupportedProjectSchemaError，不降级、不消费记录。"""
    project_dir = _write_project(
        tmp_projects,
        "demo",
        {"schema_version": CURRENT_SCHEMA_VERSION, "name": "demo", "characters": {}, "episodes": []},
    )
    asset_file = project_dir / "assets" / "characters" / "hero.png"
    asset_file.parent.mkdir(parents=True)
    asset_file.write_bytes(b"png-bytes")
    record = project_trash.record_deletion(
        project_dir,
        {"kind": "asset", "asset_type": "character", "name": "Hero"},
        ["assets/characters/hero.png"],
        snapshot=True,
        before={
            "project.json": json.dumps(
                {
                    "schema_version": 21,
                    "name": "demo",
                    "characters": {"Hero": {"name": "Hero", "character_sheet": "assets/characters/hero.png"}},
                    "episodes": [],
                }
            ).encode("utf-8"),
        },
        histories={},
    )
    trash_before = _snapshot_tree(project_trash.trash_dir(project_dir))
    project_json_before = (project_dir / "project.json").read_bytes()

    with pytest.raises(UnsupportedProjectSchemaError) as excinfo:
        project_trash.restore(project_dir, record.id)

    assert excinfo.value.schema_version == 21
    assert MIN_SUPPORTED_APP_VERSION in str(excinfo.value)
    assert [r.id for r in project_trash.list_records(project_dir)] == [record.id]
    assert not asset_file.exists()
    assert _snapshot_tree(project_trash.trash_dir(project_dir)) == trash_before
    assert (project_dir / "project.json").read_bytes() == project_json_before


@pytest.mark.parametrize(
    ("case_name", "entries", "expected_error_key"),
    [
        (
            "non-object-json",
            [("demo/project.json", "[]"), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "directory-entry",
            [("demo/project.json/", b""), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "nested-under-project-json-dir",
            [("demo/project.json/nested.txt", "x"), ("demo/versions/versions.json", "{}")],
            "arch_zip_unparsable_member",
        ),
        (
            "duplicate-project-json",
            [
                ("demo/project.json", json.dumps({"schema_version": CURRENT_SCHEMA_VERSION, "title": "First"})),
                ("demo/project.json", json.dumps({"schema_version": 21, "title": "Second"})),
                ("demo/versions/versions.json", "{}"),
            ],
            "arch_multiple_project_json",
        ),
    ],
)
def test_zip_preflight_rejects_malformed_or_duplicate_project_json_before_extraction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_name: str,
    entries: list[tuple[str, str | bytes]],
    expected_error_key: str,
):
    """ZIP 预检拒绝非对象 project.json、目录型 project.json/ 与重复 project.json，返回 400 且绝不解包。"""
    archive_path = tmp_path / f"{case_name}.zip"
    with zipfile.ZipFile(archive_path, "w") as zf:
        for arcname, payload in entries:
            zf.writestr(arcname, payload)

    import shutil

    pm = ProjectManager(tmp_path / "data")
    service = ProjectArchiveService(pm)

    def _forbid_extract(*_args, **_kwargs):
        raise AssertionError("extraction must not run when preflight fails")

    monkeypatch.setattr(shutil, "copyfileobj", _forbid_extract)

    with pytest.raises(ProjectArchiveValidationError) as excinfo:
        service.import_project_archive(archive_path)

    assert excinfo.value.status_code == 400
    assert [err.key for err in excinfo.value.errors] == [expected_error_key]
    assert pm.list_projects() == []


def test_cleanup_retains_recovery_backups_until_schema_promotion_succeeds(tmp_projects: Path) -> None:
    project_dir = _write_project(
        tmp_projects,
        "p1",
        {
            "schema_version": 21,
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        },
    )
    backups = [
        project_dir / "project.json.bak.v21-100000000",
        project_dir / "scripts" / "episode_1.json.bak.v21-100000000",
        project_dir / ".arcreel_artifacts.json.bak.v21-100000000",
    ]
    expired = time.time() - 8 * 86400
    for backup in backups:
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text("recovery", encoding="utf-8")
        os.utime(backup, (expired, expired))

    cleanup_stale_backups(tmp_projects, max_age_days=7)

    assert all(backup.exists() for backup in backups)


def test_cleanup_reclaims_every_backup_the_draft_rename_leaves_behind(tmp_projects: Path) -> None:
    project_dir = _write_project(
        tmp_projects,
        "p1",
        {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        },
    )
    drafts_dir = project_dir / "drafts" / "episode_1"
    drafts_dir.mkdir(parents=True)
    backups = [
        drafts_dir / "step1_normalized_script.json.bak.v9-100000000",
        drafts_dir / "step1_segments.invalid.json.bak.v9-100000000",
        drafts_dir / "step1_reference_units.md.bak.v9-100000000",
        drafts_dir / "script_plan_segments.json.bak.v7-100000000",
        project_dir / ".arcreel_artifacts.json.bak.v9-100000000",
    ]
    expired = time.time() - 8 * 86400
    for backup in backups:
        backup.write_text("stale", encoding="utf-8")
        os.utime(backup, (expired, expired))

    cleanup_stale_backups(tmp_projects, max_age_days=7)

    assert [backup for backup in backups if backup.exists()] == []


@pytest.mark.invariant
@io_property_settings()
@given(
    plan=st.sampled_from(
        [
            ("script_plan_segments.json", "segments", "segment_id", "S"),
            ("script_plan_normalized_script.json", "scenes", "scene_id", "S"),
            ("script_plan_reference_units.json", "units", "unit_id", "U"),
        ]
    ),
    highest=st.integers(1, 1000),
    lines=st.lists(st.sampled_from(["好", "Wait here", "Đợi đã", "Стой"]), min_size=1, max_size=4),
    target=st.sampled_from([".migration_report.json", "project.json", "revisions/timeline/tl-1234abcd/2.json"]),
)
def test_interrupted_upgrade_keeps_original_and_retries_all_changes(plan, highest, lines, target):
    filename, items, field, letter = plan
    with TemporaryDirectory() as tmp:
        entry = {"episode": 1, "item_id_high_water": 17, "stale_script_plan_revision": "old"}
        root = _write_project(
            Path(tmp).resolve() / "projects",
            "demo",
            {"schema_version": 22, "episodes": [entry], "grid_storyboard": True},
        )
        SQLiteHistory(root).create({})
        draft = root / "drafts/episode_1" / filename
        draft.parent.mkdir(parents=True)
        draft.write_text(json.dumps({items: [{field: f"E1{letter}{highest}"}]}))
        script = root / "scripts/episode_1.json"
        script.parent.mkdir(exist_ok=True)
        prompt = {"action": "Wave", "dialogue": [{"speaker": "Lin", "line": line} for line in lines]}
        scene = {"scene_id": "E1S1", "video_prompt": prompt}
        script.write_text(json.dumps({"episode": 1, "content_mode": "drama", "scenes": [scene]}))
        orphan = root / "source/snapshots/note.txt"
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_text("失去归属的旧原文")
        timeline = root / "edit_timelines/episode_1/tl-1234abcd.json"
        timeline.parent.mkdir(parents=True)
        timeline.write_text(
            json.dumps(
                {
                    "id": timeline.stem,
                    "episode": 1,
                    "name": "初剪",
                    "next_clip_number": 2,
                    "created_at": "2026-01-01",
                    "revisions": [
                        {
                            "number": n,
                            "author": {"kind": "creator"},
                            "summary": "调整",
                            "created_at": "2026-01-01",
                            "content": {"clips": [{"id": "c1", "unit_id": "E1S1", "source_volume": 1, "reason": line}]},
                        }
                        for n, line in enumerate([*lines, "结尾"], 1)
                    ],
                }
            )
        )
        inputs = [root / "project.json", draft, script, timeline, orphan]
        original = [path.read_bytes() for path in inputs]
        replace = os.replace

        interrupted = False

        def interrupt(src, dst, **kwargs):
            nonlocal interrupted
            if Path(dst) == root / target and not interrupted:
                interrupted = True
                assert visible_migration_report(root) is None
                raise OSError("disk full")
            return replace(src, dst, **kwargs)

        with pytest.MonkeyPatch.context() as failure:
            failure.setattr(os, "replace", interrupt)
            with pytest.raises(OSError, match="disk full"):
                migrate_project_dir(root)
        assert [path.read_bytes() for path in inputs] == original
        assert visible_migration_report(root) is None
        assert migrate_project_dir(root)
        assert not migrate_project_dir(root)
        assert not draft.exists()
        from lib.edit_timeline.store import EditTimelineStore

        store = EditTimelineStore(ProjectManager.for_project_dir(root), root.name)
        assert [store.load(timeline.stem, n)[1].content.clips[0].reason for n in range(1, len(lines) + 2)] == [
            *lines,
            "结尾",
        ]
        from lib.script.reference_video.text_parser import line_speech_marks, split_prompt_lines

        upgraded = json.loads(script.read_bytes())["scenes"][0]
        assert "utterances" not in upgraded
        assert [
            mark.text
            for prompt_line in split_prompt_lines(upgraded["video_prompt"])
            for mark in line_speech_marks(prompt_line)
        ] == lines
        project = json.loads((root / "project.json").read_bytes())
        assert project["schema_version"] == 23
        assert "grid_storyboard" not in project
        assert project["episodes"] == [{"episode": 1, "item_id_high_water": max(17, highest)}]
        report = visible_migration_report(root)
        assert report
        assert {item.file for item in report.adjusted} == {
            "project.json",
            draft.relative_to(root).as_posix(),
            timeline.relative_to(root).as_posix(),
            orphan.relative_to(root).as_posix(),
        }
        assert [
            (a.params["revision"], a.params["clips"]) for a in report.adjusted if a.code == "timeline_range_unknown"
        ] == [(str(n), "c1") for n in range(1, len(lines) + 2)]
        [backup] = [item.backup for item in report.adjusted if item.file == "source/snapshots/note.txt"]
        assert backup
        assert (root / backup).read_bytes() == original[-1]


@pytest.mark.invariant
@io_property_settings()
@given(script=st.sampled_from(["scripts/episode_2.json", "scripts/custom.json"]), conflict=st.booleans())
def test_restoring_v22_episode_then_shot_keeps_only_their_own_originals(script, conflict):
    with TemporaryDirectory() as tmp, patch("time.time", return_value=1800000000):
        _restore_v22_episode(Path(tmp) / "projects", script, conflict)


def _restore_v22_episode(tmp_projects: Path, script: str, conflict: bool):
    root = _write_project(tmp_projects, "demo", {"schema_version": CURRENT_SCHEMA_VERSION, "episodes": []})
    draft = "drafts/episode_2/script_plan_segments.json"
    before = {"schema_version": 22, "episodes": [{"episode": 1}, {"episode": 2, "script_file": script}]}

    def original(episode: int) -> bytes:
        prompt = {"action": "Wave", "dialogue": [{"speaker": "Lin", "line": "Stay"}]}
        scene = {"scene_id": f"E{episode}S1", "utterances": [], "video_prompt": prompt}
        return json.dumps({"episode": episode, "content_mode": "drama", "scenes": [scene]}).encode()

    deleted = original(2)
    record = project_trash.record_deletion(
        root,
        {"kind": "episode", "id": 2},
        [],
        snapshot=True,
        before={"project.json": json.dumps(before).encode(), "scripts/episode_1.json": original(1)},
        archived_bytes={
            draft: b'{"segments": [{"segment_id":"E2S09"}]}',
            "source/episode_2.txt": b"text",
            script: deleted,
        },
    )
    project_trash.restore(root, record.id)
    assert (root / "source/episode_2.txt").read_bytes() == b"text"
    assert not (root / draft).exists()
    assert json.loads((root / "project.json").read_bytes())["episodes"][0]["item_id_high_water"] == 9
    report = visible_migration_report(root)
    assert report
    assert {item.file for item in report.adjusted} == {draft, script, "source/episode_2.txt"}
    [source] = [item for item in report.adjusted if item.code == "source_original_preserved"]
    assert source.backup
    assert (root / source.backup).read_bytes() == b"text"
    [kept] = [item for item in report.adjusted if item.code == "prompt_original_preserved"]
    assert kept.backup
    assert (root / kept.backup).read_bytes() == deleted
    assert set((root / "scripts").iterdir()) == {root / script, root / kept.backup}
    from lib.script.reference_video.text_parser import line_speech_marks, split_prompt_lines

    scene = json.loads((root / script).read_bytes())["scenes"][0]
    assert "utterances" not in scene
    assert isinstance(scene["video_prompt"], str)
    assert [m.text for line in split_prompt_lines(scene["video_prompt"]) for m in line_speech_marks(line)] == []

    # 单镜头写回要求使用规范脚本名。同一秒恢复更早删除的镜头，已有的整集原件仍须可取。
    if script != "scripts/episode_2.json":
        return
    snapshot = json.loads(deleted)
    shot = dict(snapshot["scenes"][0], scene_id="E2S2")
    if not conflict:
        del shot["utterances"]
    snapshot["scenes"].append(shot)
    earlier = json.dumps(snapshot).encode()
    entry = project_trash.record_deletion(
        root,
        {"kind": "script_entry", "id": "E2S2", "episode": 2, "script_file": Path(script).name},
        [],
        snapshot=True,
        before={"project.json": json.dumps(before).encode(), "scripts/episode_1.json": original(1), script: earlier},
    )
    if conflict:
        rmdir = os.rmdir

        def interrupt(path, **kwargs):
            if Path(path) == project_trash.trash_dir(root) / entry.id:
                raise OSError(errno.EBUSY, "busy")
            return rmdir(path, **kwargs)

        with patch.object(os, "rmdir", interrupt), pytest.raises(OSError, match="busy"):
            project_trash.restore(root, entry.id)
        assert visible_migration_report(root) == report
        assert list((root / "scripts").glob("*.kept.*")) == [root / kept.backup]
    project_trash.restore(root, entry.id)
    _, restored = json.loads((root / script).read_bytes())["scenes"]
    assert "utterances" not in restored
    assert [m.text for line in split_prompt_lines(restored["video_prompt"]) for m in line_speech_marks(line)] == (
        [] if conflict else ["Stay"]
    )
    merged = visible_migration_report(root)
    assert merged
    assert (root / kept.backup).read_bytes() == deleted
    assert all(item in merged.adjusted for item in report.adjusted)
    added = [item for item in merged.adjusted if item not in report.adjusted]
    if conflict:
        [preserved] = added
        assert (preserved.code, preserved.file) == ("prompt_original_preserved", script)
        assert preserved.backup
        assert (root / preserved.backup).read_bytes() == earlier
    else:
        assert not added


def test_ad_upgrade_keeps_conflicting_source_recoverable(tmp_projects: Path):
    root = _write_project(
        tmp_projects,
        "ad",
        {
            "schema_version": 22,
            "content_mode": "ad",
            "brief": "简报",
            "episodes": [{"episode": 1, "source_origin": "own"}],
        },
    )
    SQLiteHistory(root).create({})
    source = root / "source/episode_1.txt"
    source.parent.mkdir()
    source.write_bytes(b"local\r\n")
    assert migrate_project_dir(root)
    assert source.read_text() == "简报"
    assert "brief" not in json.loads((root / "project.json").read_bytes())
    report = visible_migration_report(root)
    assert report
    [kept] = report.adjusted
    assert kept.episode == 1
    assert kept.backup
    assert (root / kept.backup).read_bytes() == b"local\r\n"
    assert not migrate_project_dir(root)


def test_prompt_upgrade_respects_edited_speech_and_preserves_conflicting_original(tmp_projects: Path):
    root = _write_project(
        tmp_projects,
        "demo",
        {"schema_version": 22, "episodes": [{"episode": 1, "script_file": "scripts/custom.json"}, {"episode": 2}]},
    )
    SQLiteHistory(root).create({})
    script = root / "scripts/custom.json"
    script.parent.mkdir(exist_ok=True)
    edited = {"kind": "dialogue", "speaker": "Lin", "text": "Go"}
    old = {"speaker": "Lin", "line": "Stay"}
    scenes = [
        {"scene_id": "E1S1", "utterances": [edited, edited], "video_prompt": {"action": "Wave", "dialogue": [old]}},
        {"scene_id": "E1S2", "voiceover": ["Morning"], "video_prompt": {"action": "Turn", "dialogue": [old]}},
        {"scene_id": "E1S3", "video_prompt": "Hand edit\nDialogue:\n- Speaker: Lin\n  Line: Leave\n  Extra: custom"},
    ]
    script.write_text(json.dumps({"episode": 1, "content_mode": "drama", "scenes": scenes}))
    original = script.read_bytes()
    foreign = script.with_name("episode_2.json")
    foreign.write_bytes(original)
    assert migrate_project_dir(root)
    from lib.script.reference_video.text_parser import line_speech_marks, split_prompt_lines

    first, second, third = json.loads(script.read_bytes())["scenes"]
    assert "utterances" not in first
    assert [
        (m.speaker, m.text) for line in split_prompt_lines(first["video_prompt"]) for m in line_speech_marks(line)
    ] == [
        ("Lin", "Go"),
        ("Lin", "Go"),
    ]
    assert "utterances" not in second
    assert [
        (m.speaker, m.text) for line in split_prompt_lines(second["video_prompt"]) for m in line_speech_marks(line)
    ] == [
        ("Lin", "Stay"),
    ]
    assert second["voiceover"] == "Morning"
    assert second["needs_replan"] is True
    assert third == scenes[2]
    assert foreign.read_bytes() == original
    report = visible_migration_report(root)
    assert report
    assert report.adjusted[0].code == "prompt_original_preserved"
    assert (root / report.adjusted[0].backup).read_bytes() == original
    assert not migrate_project_dir(root)


@pytest.mark.invariant
@io_property_settings()
@given(
    edited=st.booleans(),
    proof=st.booleans(),
    tail=st.sampled_from(["终", "🌱", "До свидания"]),
    b=st.sampled_from(["source/b.txt", "source/Episode_2.TXT"]),
    version=st.sampled_from(["live", "snapshot", "unknown"]),
)
@example(False, True, "终", "source/Episode_2.TXT", "live")
@example(True, True, "终", "source/b.txt", "snapshot")
@example(True, True, "终", "source/b.txt", "unknown")
def test_episode_source_upgrade_preserves_local_edits_and_only_rebuilds_proven_ranges(edited, proof, tail, b, version):
    import hashlib

    with TemporaryDirectory() as tmp:
        a = "source/a.txt"
        texts = {a: "前半", b: "后" + tail}
        fingerprints = {k: hashlib.sha256(text.encode()).hexdigest() for k, text in texts.items()}
        if not proof:
            fingerprints.pop(a)
        pm = ProjectManager(Path(tmp))
        root = _write_project(
            pm.projects_dir,
            "demo",
            {
                "schema_version": 22,
                "whole_source_files": [{"source_file": rel, "source_kind": "screenplay"} for rel in texts],
                "source_fingerprints": fingerprints,
                "episodes": [
                    {
                        "episode": 1,
                        "source_origin": "whole_source",
                        "ledger_status": "planned",
                        "source_range": {"source_file": a, "start": 1, "end_file": b, "end": 1},
                    }
                ],
            },
        )
        SQLiteHistory(root).create({})
        (root / "source").mkdir()
        for rel, text in texts.items():
            (root / rel).write_text(text)
        if version == "snapshot":
            snapshots = root / "source/snapshots"
            snapshots.mkdir()
            (snapshots / Path(b).name).write_text(texts[b])
        if version != "live":
            (root / b).write_bytes(b"XXX\r\n" + texts[b].encode())
        source = root / "source/episode_1.txt"
        if edited:
            source.write_text("本集手改")
        (root / "source/episode_01.txt").write_text("另一份")
        assert migrate_project_dir(root)
        assert not migrate_project_dir(root)
        project = json.loads((root / "project.json").read_bytes())
        first, last = whole_source_files(project)
        assert first == a
        left = read_whole_source(pm, "demo")
        if version == "unknown":
            assert left
            assert left.exhausted
            assert not project["source_remaining"]
        else:
            assert left
            assert not left.exhausted
            assert (left.offset, left.text, left.source_kind) == (1, tail, "screenplay")
            assert project["split_position"] == {"source_file": last, "offset": 1}
        episode = project["episodes"][0]
        assert "source_range" not in episode
        assert "ledger_status" not in episode
        if edited or (proof and version != "unknown"):
            assert episode["source_kind"] == "screenplay"
            assert source.read_text() == ("本集手改" if edited else "半后")
        else:
            assert not source.exists()
        report = visible_migration_report(root)
        assert report
        kept = {(root / item.backup).read_bytes() for item in report.adjusted if item.backup}
        assert "另一份".encode() in kept
        if version != "live":
            assert b"XXX\r\n" + texts[b].encode() in kept
        if version == "unknown":
            assert any(
                item.code == "source_unresolved" and item.episode is None and item.file == b for item in report.adjusted
            )
        if edited:
            assert "本集手改".encode() in kept


def test_cleanup_resolves_bare_bound_script_under_scripts(tmp_projects: Path) -> None:
    project = _write_project(
        tmp_projects,
        "demo",
        {"schema_version": CURRENT_SCHEMA_VERSION, "episodes": [{"episode": 1, "script_file": "episode_1.json"}]},
    )
    (project / "scripts").mkdir()
    backup = project / "scripts" / "episode_1.json.bak.v22-100000000"
    unrelated = project / backup.name
    expired = time.time() - 8 * 86400
    for path in backup, unrelated:
        path.write_bytes(b"old")
        os.utime(path, (expired, expired))

    cleanup_stale_backups(tmp_projects)

    assert not backup.exists()
    assert unrelated.exists()
