from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from server.services.episodes.planning import PatchEpisodeMetaRequest, patch_episode_meta
from server.services.project.trash_service import RestoreTrashRecordRequest, list_trash_records, restore_trash_record
from server.services.runtime import CallerContext, NoArguments, ProjectScope, Services, ToolRequest

pytestmark = pytest.mark.unit


async def test_trash_tools_return_project_not_found_instead_of_internal_error(tmp_path: Path) -> None:
    projects = ProjectManager(data_root=tmp_path)
    services = cast(Services, SimpleNamespace(projects=projects))
    missing_scope = ProjectScope(project_name="deleted-project", data_root=tmp_path)
    caller = CallerContext(user_id="user-1", source="mcp")

    listed = await list_trash_records(ToolRequest(value=NoArguments()), missing_scope, caller, services)
    assert listed.problem is not None
    assert listed.problem.code == "project_not_found"

    restored = await restore_trash_record(
        ToolRequest(value=RestoreTrashRecordRequest(record_id="0" * 32)), missing_scope, caller, services
    )
    assert restored.problem is not None
    assert restored.problem.code == "project_not_found"

    invalid_scope = ProjectScope(project_name="invalid_slug", data_root=tmp_path)
    invalid_listed = await list_trash_records(ToolRequest(value=NoArguments()), invalid_scope, caller, services)
    assert invalid_listed.problem is not None
    assert invalid_listed.problem.code == "invalid_input"


def test_list_records_skips_non_object_record_json(tmp_path: Path) -> None:
    record_dir = project_trash.trash_dir(tmp_path) / "20261226T120000Z-aaaaaaaa"
    record_dir.mkdir(parents=True)
    (record_dir / "record.json").write_text("[]", encoding="utf-8")
    assert project_trash.list_records(tmp_path) == []


async def test_patch_episode_meta_maps_missing_and_invalid_scripts_to_domain_problems(tmp_path: Path) -> None:
    projects = ProjectManager(data_root=tmp_path)
    project_dir = projects.projects_dir / "demo"
    (project_dir / "scripts").mkdir(parents=True)
    (project_dir / "project.json").write_text(
        '{"schema_version": 23, "name": "demo", "episodes": []}', encoding="utf-8"
    )

    services = cast(Services, SimpleNamespace(projects=projects))
    scope = ProjectScope(project_name="demo", data_root=tmp_path)
    caller = CallerContext(user_id="user-1", source="mcp")

    missing = await patch_episode_meta(
        ToolRequest(value=PatchEpisodeMetaRequest(script="episode_99.json", field="title", value="新标题")),
        scope,
        caller,
        services,
    )
    assert missing.problem is not None
    assert missing.problem.code == "file_not_found"

    script = project_dir / "scripts" / "episode_1.json"
    original = '{"episode": 2, "title": "原始标题"}'
    script.write_text(original, encoding="utf-8")
    invalid = await patch_episode_meta(
        ToolRequest(value=PatchEpisodeMetaRequest(script=script.name, field="title", value="新标题")),
        scope,
        caller,
        services,
    )
    assert invalid.problem is not None
    assert invalid.problem.code == "invalid_input"
    assert script.read_text(encoding="utf-8") == original
