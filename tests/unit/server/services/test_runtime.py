"""Shared service runtime contracts: script filename validation, migration-safe batch reads,
cancellation-shielded sync transactions, and host-independence checks.
"""

import ast
import asyncio
import threading
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest

from lib.catalog.errors import ModelNotInCatalogError
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_migration_failure import ProjectMigrationError
from server import text_generation as shared_text_generation
from server.services.media import batch_submission
from server.services.media.batch_submission import GenerationBatchToolRequest, get_generation_batch
from server.services.project import orientation
from server.services.project.orientation import ModelCapabilitiesRequest, get_model_capabilities
from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest, validate_script_filename


class _MinimalProjects:
    def __init__(self, project: dict):
        self.project = project

    def get_project_path(self, name: str) -> Path:
        assert name == "demo"
        return Path("/projects/demo")

    def load_project(self, name: str) -> dict:
        assert name == "demo"
        return self.project


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        imported
        for node in ast.walk(tree)
        for imported in (
            [node.module]
            if isinstance(node, ast.ImportFrom) and node.module
            else [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else []
        )
    }


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "scripts/episode_1.json",
        "../etc/passwd",
        "sub/dir/file.json",
        "a\\b.json",
        ".",
        "..",
    ],
)
def test_validate_script_filename_rejects_paths(bad: str) -> None:
    with pytest.raises(ValueError, match=r"script (文件名不能为空|必须是纯文件名，禁止路径分隔符)"):
        validate_script_filename(bad)


@pytest.mark.parametrize("bad", [1, None, ["episode_1.json"], {"name": "episode_1.json"}])
def test_validate_script_filename_rejects_non_string_agent_args(bad: object) -> None:
    """Agent 传来的是原始 JSON 值，非字符串同样要落成 ValueError。"""

    with pytest.raises(ValueError, match="script 文件名不能为空"):
        validate_script_filename(bad)


def test_validate_script_filename_accepts_basename() -> None:
    assert validate_script_filename("episode_1.json") == "episode_1.json"


async def test_video_capabilities_model_not_in_catalog_guides_reselect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        orientation,
        "resolve_agent_video_capabilities",
        AsyncMock(side_effect=ModelNotInCatalogError(provider_id="ark", model_id="old-video", media_type="video")),
    )

    outcome = await get_model_capabilities(
        ToolRequest(ModelCapabilitiesRequest(media_type="video")),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="session_mcp"),
        Services(
            projects=_MinimalProjects({"generation_mode": "storyboard"}),
            workflow_planner=object(),
            capabilities=object(),
        ),
    )

    assert outcome.problem is not None
    assert outcome.problem.code == "model_not_in_provider_catalog"
    assert outcome.problem.action == "configure_provider"
    assert outcome.problem.params == {"provider": "ark", "model": "old-video"}


async def test_generation_batch_remains_readable_when_project_migration_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Queue:
        calls: ClassVar[list[dict]] = []

        async def get_generation_batch(self, **kwargs):
            self.calls.append(kwargs)
            return {"batch_id": "batch-1", "done": False}

    def _blocked_resolver(*_args):
        raise ProjectMigrationError("project schema is outdated")

    monkeypatch.setattr(batch_submission, "active_artifact_currency_resolver", _blocked_resolver)
    queue = _Queue()
    outcome = await get_generation_batch(
        ToolRequest(GenerationBatchToolRequest(batch_id="batch-1")),
        ProjectScope("demo", Path("/projects")),
        CallerContext(user_id="u1", source="mcp"),
        Services(
            projects=_MinimalProjects({}),
            workflow_planner=object(),
            capabilities=object(),
            queue=queue,
        ),
    )

    assert outcome.value == {"batch_id": "batch-1", "done": False}
    assert queue.calls == [
        {
            "project_name": "demo",
            "batch_id": "batch-1",
            "user_id": "u1",
            "resolver": None,
        }
    ]


async def test_sync_transaction_finishes_worker_before_propagating_cancellation() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def transaction() -> None:
        started.set()
        release.wait()
        finished.set()

    task = asyncio.create_task(run_sync_transaction(transaction))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        task_results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)

    assert isinstance(task_results[0], asyncio.CancelledError)
    assert finished.is_set()


@pytest.mark.parametrize("module", [shared_text_generation], ids=lambda module: module.__name__)
def test_shared_text_and_draft_handlers_stay_host_independent(module) -> None:
    path = Path(module.__file__)
    shared_imports = _imported_modules(path)

    assert "claude_agent_sdk" not in shared_imports
    assert not any(
        name.startswith(("server.agent_runtime", "server.agent_toolset.embedded", "server.agent_toolset.remote"))
        for name in shared_imports
    )
    assert '"is_error"' not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("entry_ids", [(1,), (["E1U01"],), ({"id": "E1U01"},)])
def test_text_generation_request_rejects_non_string_entry_ids(entry_ids: tuple[object, ...]) -> None:
    """entry_ids 经队列 payload JSON 往返回来，元素类型必须真的校验。"""

    with pytest.raises(ValueError, match="entry_ids must be non-empty strings"):
        shared_text_generation.TextGenerationRequest(episode=1, entry_ids=entry_ids)


def test_source_language_accepts_russian() -> None:
    """source_language 白名单包含 ru，俄语项目可保存；未登记语言仍被拒。"""
    from server.services.project.project_settings_patch import (
        SOURCE_LANGUAGE_VALUES,
        coerce_project_setting_value,
    )

    assert "ru" in SOURCE_LANGUAGE_VALUES
    assert coerce_project_setting_value("source_language", "ru") == "ru"
    with pytest.raises(ValueError, match="source_language"):
        coerce_project_setting_value("source_language", "klingon")


def test_unexpected_problem_hides_raw_exception_and_logs_sanitized_diagnostic(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from server.services.runtime import unexpected_problem

    secret_url = "https://bucket.example.com/key.png?X-Amz-Signature=deadbeef123456&X-Amz-Credential=AKIASECRET"
    with caplog.at_level(logging.WARNING, logger="server.services.runtime"):
        problem = unexpected_problem("rename_asset", RuntimeError(f"/Users/host/secret failed {secret_url}"))

    assert problem.code == "internal_error"
    assert "/Users/host/secret" not in problem.detail
    assert "deadbeef123456" not in problem.detail
    assert "AKIASECRET" not in problem.detail
    assert any("unexpected tool error in rename_asset" in rec.message for rec in caplog.records)
    assert all("deadbeef123456" not in rec.message for rec in caplog.records)
