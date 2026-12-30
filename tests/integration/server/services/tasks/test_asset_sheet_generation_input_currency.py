"""资产图与衍生资产图任务执行：生成后判 current；生成输入不成立时在解析供应商通道与付费前失败。"""

import pytest

from lib.generation.task_failure import parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _
from lib.infra.api_errors import BadRequestError
from server.services.tasks import derivative_sheet_tasks, generation_tasks
from tests.factories import make_display_names
from tests.fakes import use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _seed_project(tmp_path):
    pm, project_path = seed_real_task_project(tmp_path)
    mutate_project_json(
        project_path,
        lambda p: p["characters"]["Alice"].__setitem__(
            "derivatives", {"劲装": {"description": "换上劲装", "character_sheet": ""}}
        ),
    )
    return pm, project_path


def _patch(monkeypatch, pm, generator, lanes=None):
    resolve = fake_resolve_ctx(generator, seen_lane_requests=lanes)
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, resolve)
    monkeypatch.setattr(derivative_sheet_tasks, "resolve_generation_context", resolve)


def _zh(key, **params):
    return _(key, locale="zh", **params)


async def test_missing_original_is_refused_before_the_provider_is_resolved(tmp_path, monkeypatch):
    pm, project_path = _seed_project(tmp_path)
    (project_path / "characters" / "refs" / "Alice-ref.png").unlink()
    generator = FakeGenerator(project_path)
    lanes: list[dict] = []
    _patch(monkeypatch, pm, generator, lanes)

    with pytest.raises(BadRequestError) as refused:
        await generation_tasks.execute_asset_sheet_task("character", "demo", "Alice", {})

    assert refused.value.key == "asset_original_missing"
    stored = encode_task_failure_message(refused.value)
    assert parse_failure(stored)[0] == "asset_original_missing"
    assert (
        render_failure(stored, _zh, make_display_names())
        == "声明的原图读不到：角色「Alice」；请重新上传原图，或清除原图字段"
    )
    assert lanes == []
    assert generator.image_calls == []


async def test_derivative_without_a_usable_owner_sheet_is_refused_with_every_gap(tmp_path, monkeypatch):
    pm, project_path = _seed_project(tmp_path)
    (project_path / "characters" / "Alice.png").unlink()
    project = pm.load_project("demo")
    project["characters"]["Alice"]["derivatives"]["劲装"]["description"] = ""
    pm.save_project("demo", project)
    generator = FakeGenerator(project_path)
    lanes: list[dict] = []
    _patch(monkeypatch, pm, generator, lanes)

    with pytest.raises(BadRequestError) as refused:
        await derivative_sheet_tasks.execute_derivative_sheet_task("character", "demo", "Alice/劲装", {})

    assert refused.value.key == "derivative_description_required"
    assert refused.value.params["gaps"] == [
        {"code": "derivative_description_required", "asset_type": "character", "name": "劲装"},
        {"code": "derivative_owner_sheet_missing", "asset_type": "character", "name": "Alice"},
    ]
    stored = encode_task_failure_message(refused.value)
    assert parse_failure(stored)[0] == "derivative_description_required"
    detail = render_failure(stored, _zh, make_display_names())
    assert "衍生「劲装」还没有填写变化描述" in detail
    assert "本体「Alice」还没有资产图" in detail
    assert lanes == []
    assert generator.image_calls == []
