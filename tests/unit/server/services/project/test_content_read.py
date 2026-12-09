"""Unit tests for project content & file readers: snapshot revision consistency,
business-file allowlist, symlink/TOCTOU resistance, and size limits.
"""

import os
import threading
from pathlib import Path

import pytest

from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.services.project import content_read
from server.services.project.content_read import (
    BUSINESS_FILE_MAX_BYTES,
    EpisodeScriptRequest,
    ListProjectFilesRequest,
    ProjectFileRequest,
    ScriptPlanContentRequest,
    get_episode_script,
    get_project_content,
    get_script_plan_content,
    list_project_files,
    read_project_file,
)
from server.services.runtime import CallerContext, NoArguments, ProjectScope, Services, ToolRequest


@pytest.mark.usefixtures("video_request_facts")
async def test_content_readers_return_body_and_revision_from_the_same_snapshot(tmp_path: Path, monkeypatch) -> None:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "scripts").mkdir(parents=True)
    script_plan_dir = project_dir / "drafts" / "episode_1"
    script_plan_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text(
        f'{{"content_mode":"drama","schema_version":{CURRENT_PROJECT_SCHEMA_VERSION}}}', encoding="utf-8"
    )
    (project_dir / "scripts" / "episode_1.json").write_text(
        '{"episode":1,"title":"第一集","scenes":[]}', encoding="utf-8"
    )
    (script_plan_dir / "script_plan_normalized_script.json").write_text(
        '{"title":"第一集","scenes":[]}', encoding="utf-8"
    )
    projects = ProjectManager(tmp_path)
    services = Services(projects=projects, workflow_planner=object(), capabilities=object())
    scope = ProjectScope("demo", tmp_path)
    caller = CallerContext(user_id="u1", source="mcp")
    caller_thread = threading.get_ident()
    reader_threads: list[int] = []
    original_load_project = projects.load_project
    original_load_script_readonly = projects.load_script_readonly

    def tracked_load_project(project_name: str) -> dict:
        reader_threads.append(threading.get_ident())
        return original_load_project(project_name)

    def tracked_load_script_readonly(project_name: str, filename: str) -> dict:
        reader_threads.append(threading.get_ident())
        return original_load_script_readonly(project_name, filename)

    monkeypatch.setattr(projects, "load_project", tracked_load_project)
    monkeypatch.setattr(projects, "load_script_readonly", tracked_load_script_readonly)

    project = await get_project_content(ToolRequest(NoArguments()), scope, caller, services)
    script = await get_episode_script(
        ToolRequest(EpisodeScriptRequest(script="episode_1.json")), scope, caller, services
    )
    script_plan = await get_script_plan_content(
        ToolRequest(ScriptPlanContentRequest(episode_id=1)), scope, caller, services
    )

    assert project.problem is None
    assert project.value is not None
    assert project.value.project == {"content_mode": "drama", "schema_version": CURRENT_PROJECT_SCHEMA_VERSION}
    assert project.value.revision.startswith("sha256-v1:")
    assert script.problem is None
    assert script.value is not None
    assert script.value.script["title"] == "第一集"
    assert script.value.revision.startswith("sha256-v1:")
    assert script_plan.problem is None
    assert script_plan.value is not None
    assert script_plan.value.content["title"] == "第一集"
    assert len(reader_threads) == 4
    assert all(thread != caller_thread for thread in reader_threads)


@pytest.mark.usefixtures("video_request_facts")
async def test_file_readers_share_a_business_file_allowlist_and_reject_symlinks(tmp_path: Path) -> None:
    project_dir = tmp_path / "projects" / "demo"
    (project_dir / "source").mkdir(parents=True)
    (project_dir / "scripts").mkdir()
    drafts = project_dir / "drafts" / "episode_1"
    drafts.mkdir(parents=True)
    (project_dir / "project.json").write_text('{"content_mode":"drama"}', encoding="utf-8")
    (project_dir / "source" / "novel.txt").write_text("原文", encoding="utf-8")
    (project_dir / "source" / "episode_1.txt").write_text("第一集原文", encoding="utf-8")
    (project_dir / "source" / "directory.txt").mkdir()
    (project_dir / "scripts" / "episode_1.json").write_text('{"episode":1,"scenes":[]}', encoding="utf-8")
    (drafts / "script_plan_normalized_script.json").write_text('{"title":"第一集","scenes":[]}', encoding="utf-8")
    (project_dir / ".env").write_text("SECRET=value", encoding="utf-8")
    (project_dir / "source" / "linked.txt").symlink_to(project_dir / ".env")
    projects = ProjectManager(tmp_path)
    services = Services(projects=projects, workflow_planner=object(), capabilities=object())
    scope = ProjectScope("demo", tmp_path)
    caller = CallerContext(user_id="u1", source="mcp")
    sources = await list_project_files(ToolRequest(ListProjectFilesRequest(scope="source")), scope, caller, services)
    source = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/episode_1.txt")), scope, caller, services
    )
    script_plan = await get_script_plan_content(
        ToolRequest(ScriptPlanContentRequest(episode_id=1)), scope, caller, services
    )
    files = await list_project_files(ToolRequest(ListProjectFilesRequest()), scope, caller, services)
    script = await read_project_file(
        ToolRequest(ProjectFileRequest(path="scripts/episode_1.json")), scope, caller, services
    )
    sensitive = await read_project_file(ToolRequest(ProjectFileRequest(path=".env")), scope, caller, services)
    linked = await read_project_file(ToolRequest(ProjectFileRequest(path="source/linked.txt")), scope, caller, services)
    nonregular = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/directory.txt")), scope, caller, services
    )
    traversal = await read_project_file(
        ToolRequest(ProjectFileRequest(path="../demo/project.json")), scope, caller, services
    )

    assert sources.problem is None
    assert sources.value is not None
    assert [entry.path for entry in sources.value.files] == ["source/episode_1.txt", "source/novel.txt"]
    assert source.value is not None
    assert source.value.content == "第一集原文"
    assert script_plan.value is not None
    assert script_plan.value.content["title"] == "第一集"
    assert files.value is not None
    assert {entry.path for entry in files.value.files} == {
        "project.json",
        "source/episode_1.txt",
        "source/novel.txt",
        "scripts/episode_1.json",
        "drafts/episode_1/script_plan_normalized_script.json",
    }
    assert script.value is not None
    assert script.value.content["episode"] == 1
    assert script.value.etag.startswith("sha256-v1:")
    assert sensitive.problem is not None
    assert sensitive.problem.code == "unsafe_path"
    assert linked.problem is not None
    assert linked.problem.code == "unsafe_path"
    assert nonregular.problem is not None
    assert nonregular.problem.code == "unsafe_path"
    assert traversal.problem is not None
    assert traversal.problem.code == "unsafe_path"


async def test_project_file_read_holds_the_checked_file_snapshot(tmp_path: Path, monkeypatch) -> None:
    if os.open not in os.supports_dir_fd:
        pytest.skip("requires openat-style directory descriptors")
    project_dir = tmp_path / "projects" / "demo"
    source_dir = project_dir / "source"
    source_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    source = source_dir / "novel.txt"
    source.write_text("safe", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    original_fdopen = os.fdopen

    def _swap_after_open(fd, *args, **kwargs):
        source.unlink()
        source.symlink_to(outside)
        return original_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(content_read.os, "fdopen", _swap_after_open)
    services = Services(projects=ProjectManager(tmp_path), workflow_planner=object(), capabilities=object())

    outcome = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/novel.txt")),
        ProjectScope("demo", tmp_path),
        CallerContext(user_id="u1", source="mcp"),
        services,
    )

    assert outcome.problem is None
    assert outcome.value is not None
    assert outcome.value.content == "safe"


async def test_project_file_read_rejects_oversized_regular_file(tmp_path: Path) -> None:
    project_dir = tmp_path / "projects" / "demo"
    source_dir = project_dir / "source"
    source_dir.mkdir(parents=True)
    (project_dir / "project.json").write_text("{}", encoding="utf-8")
    with (source_dir / "novel.txt").open("wb") as handle:
        handle.seek(BUSINESS_FILE_MAX_BYTES)
        handle.write(b"x")
    services = Services(projects=ProjectManager(tmp_path), workflow_planner=object(), capabilities=object())

    outcome = await read_project_file(
        ToolRequest(ProjectFileRequest(path="source/novel.txt")),
        ProjectScope("demo", tmp_path),
        CallerContext(user_id="u1", source="mcp"),
        services,
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "file_too_large"
