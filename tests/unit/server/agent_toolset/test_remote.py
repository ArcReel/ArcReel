"""远程 MCP adapter 的错误消息口径与项目作用域校验。"""

from pathlib import Path
from typing import Any

import pytest
from mcp.types import AudioContent
from pydantic import BaseModel

from lib.project.project_manager import ProjectManager
from server.agent_toolset.declaration import READ_CHECK, ToolAudio, ToolDeclaration, ToolRisk
from server.agent_toolset.remote import remote_tool, resolve_project_scope
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolProblem, ToolRequest


class _EmptyArgs(BaseModel):
    pass


async def test_remote_tool_relativizes_problem_paths_and_leaves_success_intact(tmp_path: Path) -> None:
    projects = ProjectManager(tmp_path)
    projects.create_project("demo")
    project_dir = projects.get_project_path("demo")
    record = f"{project_dir}/.migration_failure.json"

    outcomes = iter(
        [
            ToolOutcome(
                problem=ToolProblem(
                    "draft_invalid",
                    f"见 {project_dir}/drafts/x.json",
                    action=f"打开 {project_dir}/drafts",
                    params={
                        "details": [{"file": ".migration_failure.json", "violation": f"Permission denied: '{record}'"}],
                        "episode": 1,
                        "paths": (record,),
                    },
                )
            ),
            ToolOutcome(value={"message": f"{project_dir}/drafts/x.json"}),
        ]
    )

    async def _handler(
        _req: ToolRequest[_EmptyArgs], _scope: ProjectScope, _caller: CallerContext, _services: Services
    ) -> ToolOutcome[Any]:
        return next(outcomes)

    decl = ToolDeclaration(
        name="probe_tool",
        risk=ToolRisk.READ_ONLY,
        description="probe",
        request_model=_EmptyArgs,
        migration=READ_CHECK,
        domain_key="probe",
        handler=_handler,
        projection=lambda value: value,
        audio=lambda _: [ToolAudio(b"wave", "audio/wav")],
    )
    tool = remote_tool(
        decl,
        projects=projects,
        services=Services(projects=projects, capabilities=object()),
        caller=lambda: CallerContext(user_id="default", source="mcp"),
    )

    failed = await tool.run({"project": "demo"})
    assert failed.is_error is True
    assert len(failed.content) == 1
    assert failed.structured_content["problem"]["detail"] == "见 drafts/x.json"
    assert failed.structured_content["problem"]["action"] == "打开 drafts"
    assert failed.structured_content["problem"]["params"] == {
        "details": [{"file": ".migration_failure.json", "violation": "Permission denied: '.migration_failure.json'"}],
        "episode": 1,
        "paths": (".migration_failure.json",),
    }

    succeeded = await tool.run({"project": "demo"})
    assert succeeded.is_error is False
    assert succeeded.content[-1] == AudioContent(type="audio", data="d2F2ZQ==", mime_type="audio/wav")
    assert succeeded.structured_content["message"] == f"{project_dir}/drafts/x.json"


@pytest.fixture(scope="module")
def project_locations(tmp_path_factory: pytest.TempPathFactory) -> ProjectManager:
    root = tmp_path_factory.mktemp("locations")
    projects = ProjectManager(root / "data")
    (projects.projects_dir / "empty").mkdir(parents=True)
    outside = root / "outside"
    outside.mkdir()
    (outside / "project.json").write_text("{}", encoding="utf-8")
    (projects.projects_dir / "escape").symlink_to(outside, target_is_directory=True)
    return projects


@pytest.mark.parametrize(
    ("project", "error"),
    [
        pytest.param(None, ValueError, id="missing"),
        pytest.param(7, ValueError, id="non-string"),
        pytest.param("", ValueError, id="empty-name"),
        pytest.param("   ", ValueError, id="whitespace"),
        ("../demo", ValueError),
        ("demo/..", ValueError),
        ("absent", FileNotFoundError),
        ("empty", FileNotFoundError),
        ("escape", ValueError),
    ],
)
def test_invalid_project_locations(project_locations: ProjectManager, project: object, error: type[Exception]) -> None:
    with pytest.raises(error):
        resolve_project_scope(project, project_locations)
