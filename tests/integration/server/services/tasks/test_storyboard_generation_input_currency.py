"""分镜图任务执行：引用衍生、商品与上一分镜图的分镜图生成后判 current；生成输入不成立时在付费前失败。"""

import asyncio
import hashlib
import json

import pytest

from lib.artifacts.artifact_activation import active_artifact_currency_resolver
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD
from lib.artifacts.version_manager import VersionManager
from lib.generation.task_failure import parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _, render_generation_input_error
from lib.infra.api_errors import BadRequestError
from lib.infra.content_digest import canonical_json_digest
from server.services.admission.storyboard_batch import plan_storyboard_image_batch
from server.services.tasks import generation_tasks
from tests.factories import image_bytes, make_display_names
from tests.fakes import stage_and_commit, use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    fake_resolve_ctx,
    mutate_project_json,
    mutate_script_json,
    register_stale_visual_claim,
    seed_ad_task_project,
    seed_current_storyboard,
    seed_real_task_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

ITEM_ID = "E1S02"
DERIVATIVE_SHEET = "characters/derivatives/Alice/劲装.png"


def _project_with_derivative_product_and_previous(tmp_path):
    pm, project_path = seed_ad_task_project(tmp_path, with_sheet=True)
    (project_path / "products" / "保温杯.png").write_bytes(b"product-sheet")
    (project_path / DERIVATIVE_SHEET).parent.mkdir(parents=True, exist_ok=True)
    (project_path / DERIVATIVE_SHEET).write_bytes(b"derivative-sheet")
    mutate_project_json(
        project_path,
        lambda p: p["characters"]["Alice"].__setitem__(
            "derivatives", {"劲装": {"description": "换上劲装", "character_sheet": DERIVATIVE_SHEET}}
        ),
    )

    def _update_shots(script: dict) -> None:
        script["shots"][1]["characters_in_shot"] = ["Alice/劲装"]
        script["shots"][0]["generated_assets"] = {}

    mutate_script_json(project_path, _update_shots)
    seed_current_storyboard(project_path, "E1S01")
    register_stale_visual_claim(project_path, ArtifactKey.asset_sheet("character", "Alice/劲装"), DERIVATIVE_SHEET)
    return pm, project_path


def _patch(monkeypatch, pm, generator):
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator))


async def test_every_gap_is_reported_before_the_provider_is_resolved(tmp_path, monkeypatch):
    pm, project_path = _project_with_derivative_product_and_previous(tmp_path)
    mutate_script_json(project_path, lambda s: s["shots"][1].__setitem__("characters_in_shot", ["Alice/劲装", "Bob"]))
    (project_path / "products" / "refs" / "保温杯_1.jpg").unlink()
    (project_path / DERIVATIVE_SHEET).unlink()
    lane_requests: list[dict] = []
    generator = FakeGenerator(project_path)
    _patch(monkeypatch, pm, generator)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator, seen_lane_requests=lane_requests))

    with pytest.raises(BadRequestError) as refused:
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "queued prompt"}
        )

    assert refused.value.key == "asset_original_missing"
    assert refused.value.params["missing_text"] == "product: 保温杯, character: Alice/劲装, Bob"
    assert refused.value.params["gaps"] == [
        {"code": "asset_original_missing", "asset_type": "product", "name": "保温杯"},
        {"code": "reference_asset_missing", "asset_type": "character", "name": "Alice/劲装"},
        {"code": "reference_asset_unregistered", "asset_type": "character", "name": "Bob"},
    ]
    stored = encode_task_failure_message(refused.value)
    assert parse_failure(stored) == ("asset_original_missing", json.loads(json.dumps(refused.value.params)))

    def translate(key, **params):
        return _(key, locale="zh", **params)

    detail = render_generation_input_error(refused.value.key, refused.value.params, translate, make_display_names())
    assert detail == render_failure(stored, translate, make_display_names())
    assert "原图读不到：商品「保温杯」" in detail
    assert "角色「Alice/劲装」缺少可用资产图" in detail
    assert "未登记的资产名：Bob" in detail
    assert lane_requests == []
    assert generator.image_calls == []


def _composition(root, proxy="red"):
    image = image_bytes(1)
    digest = hashlib.sha256(image).hexdigest()
    path = root / f"director/snapshots/{digest}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image)
    return {
        "schema_version": 1,
        "scene_digest": "a" * 64,
        "image_digest": digest,
        "camera_id": "main",
        "aspect_ratio": "9:16",
        "mapping": [{"object_id": "actor", "proxy": proxy, "name": "Alice"}],
    }


def _apply(root, ref):
    def mutate(script):
        item = script["segments"][1]
        if ref is None:
            item.pop("composition_ref", None)
        else:
            item["composition_ref"] = ref

    return mutate_script_json(root, mutate)


def _payload(ref):
    payload = {"script_file": "episode_1.json", "prompt": "queued prompt"}
    if ref is not None:
        payload["composition_ref_digest"] = canonical_json_digest(ref)
    return payload


def _batch(pm, root, script, requested_ids):
    project = pm.load_project("demo")
    return plan_storyboard_image_batch(
        project=project,
        script=script,
        script_file="episode_1.json",
        episode=1,
        resolver=active_artifact_currency_resolver(root, project),
        project_path=root,
        image_limit=(None, ""),
        requested_ids=requested_ids,
    )


def test_batch_and_agent_pin_only_the_applied_snapshot_per_item(tmp_path):
    pm, root = seed_real_task_project(tmp_path, register_sheets=True)
    ref = _composition(root)
    script = _apply(root, ref)
    plan = _batch(pm, root, script, ["E1S01", ITEM_ID])
    for source in ("webui", "skill"):
        plain, composed = plan.task_specs(source=source)
        assert plain.payload == {"script_file": "episode_1.json", "prompt": "首镜头"}
        assert composed.payload == {**_payload(ref), "prompt": script["segments"][1]["image_prompt"]}


def test_batch_checks_composition_even_without_reference_limit(tmp_path):
    pm, root = seed_real_task_project(tmp_path)
    ref = {**_composition(root), "mapping": []}
    script = mutate_script_json(root, lambda s: s["segments"][0].update(composition_ref=ref))
    assert _batch(pm, root, script, ["E1S01"]).lanes["E1S01"] == "i2i"
    (root / f"director/snapshots/{ref['image_digest']}.png").unlink()
    assert _batch(pm, root, script, ["E1S01"]).reference_blocked == {"E1S01"}


@pytest.mark.parametrize(("queued", "current"), [(None, "red"), ("red", None), ("red", "blue")])
async def test_stale_queued_composition_stops_before_provider_resolution(tmp_path, monkeypatch, queued, current):
    pm, root = seed_real_task_project(tmp_path, register_sheets=True)
    payload = _payload(_composition(root, queued) if queued else None)
    _apply(root, _composition(root, current) if current else None)
    lane_requests = []
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(FakeGenerator(root), seen_lane_requests=lane_requests))
    with pytest.raises(BadRequestError) as refused:
        await generation_tasks.execute_storyboard_task("demo", ITEM_ID, payload)
    assert refused.value.key == "director_composition_invalid"
    assert parse_failure(encode_task_failure_message(refused.value)) == ("director_composition_invalid", {})
    assert lane_requests == []


class _StagedStoryboard:
    def __init__(self, root, *, before=lambda: None, after=lambda: None):
        self.versions = VersionManager(root)
        self.current = root / f"storyboards/scene_{ITEM_ID}.png"
        self.before = before
        self.after = after
        self.submitted = False

    async def generate_image_async(self, *, before_submit, commit_formal_output, **_kwargs):
        await asyncio.to_thread(self.before)
        await before_submit()
        self.submitted = True
        await asyncio.to_thread(self.after)
        return self.current, await stage_and_commit(
            commit_formal_output, self.current.with_suffix(".staged.png"), self.current, b"paid", {}
        )


async def test_composition_removed_after_freeze_stops_at_last_submit_check(tmp_path, monkeypatch):
    pm, root = seed_real_task_project(tmp_path, register_sheets=True)
    ref = _composition(root)
    _apply(root, ref)
    generator = _StagedStoryboard(root, before=lambda: _apply(root, None))
    _patch(monkeypatch, pm, generator)
    with pytest.raises(BadRequestError) as refused:
        await generation_tasks.execute_storyboard_task("demo", ITEM_ID, _payload(ref))
    assert refused.value.key == "director_composition_invalid"
    assert not generator.submitted


async def test_unchanged_composition_is_selected_from_the_agent_request(tmp_path, monkeypatch):
    pm, root = seed_real_task_project(tmp_path, register_sheets=True)
    script = _apply(root, _composition(root))
    (task,) = _batch(pm, root, script, [ITEM_ID]).task_specs(source="skill")
    assert task.payload is not None
    generator = _StagedStoryboard(root)
    _patch(monkeypatch, pm, generator)
    result = await generation_tasks.execute_storyboard_task("demo", ITEM_ID, task.payload)
    assert result["file_path"] == generator.current.relative_to(root).as_posix()
    assert generator.current.read_bytes() == b"paid"
    assert generator.versions.get_current_version("storyboards", ITEM_ID) == result["version"]
    assert ArtifactKey.episode_storyboard(1, ITEM_ID) in ProjectArtifactManifestAdapter(root).snapshot_entries()


@pytest.mark.parametrize(("queued", "current"), [(None, "red"), ("red", None), ("red", "blue")])
async def test_paid_storyboard_with_changed_composition_is_history_only(tmp_path, monkeypatch, queued, current):
    pm, root = seed_real_task_project(tmp_path, register_sheets=True)
    ref = _composition(root, queued) if queued else None
    replacement = _composition(root, current) if current else None
    _apply(root, ref)
    generator = _StagedStoryboard(root, after=lambda: _apply(root, replacement))
    _patch(monkeypatch, pm, generator)
    if queued:
        generator.current.write_bytes(b"original")
        generator.versions.add_version("storyboards", ITEM_ID, "original", source_file=generator.current)
        seed_current_storyboard(root, ITEM_ID)
    manifest = ProjectArtifactManifestAdapter(root)
    key = ArtifactKey.episode_storyboard(1, ITEM_ID)
    previous = manifest.snapshot_entries().get(key)
    result = await generation_tasks.execute_storyboard_task("demo", ITEM_ID, _payload(ref))
    assert result["selected_current"] is False
    versions = generator.versions.get_versions("storyboards", ITEM_ID)
    assert versions["current_version"] == (1 if queued else 0)
    history = versions["versions"][-1]
    assert history["version"] == result["version"]
    assert history["file"] == result["file_path"]
    assert (root / history["file"]).read_bytes() == b"paid"
    references = history[IMAGE_ARTIFACT_BASIS_FIELD]["inputs"]["references"]
    assert [r["mapping"] for r in references if r["role"] == "composition"] == (
        [[{"proxy": queued, "image": 1}]] if queued else []
    )
    assert manifest.snapshot_entries().get(key) == previous
    item = pm.load_script("demo", "episode_1.json")["segments"][1]
    assert item.get("composition_ref") == replacement
    if queued:
        assert generator.current.read_bytes() == b"original"
    else:
        assert not generator.current.exists()
        assert not item.get("generated_assets")
