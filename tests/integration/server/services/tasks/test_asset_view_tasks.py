import asyncio
from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactStatus
from lib.artifacts.version_manager import VersionManager
from lib.project.asset_views import AssetViewTarget
from server.http.error_handlers import register_error_handlers
from server.routers.assets import asset_views
from server.routers.projects import versions
from server.services.tasks import asset_view_tasks
from tests.fakes import use_project_manager
from tests.integration.server.derivative_sheet_support import seed_derivative_project, solid_png_bytes
from tests.integration.server.services.tasks.generation_tasks_support import fake_resolve_ctx

pytestmark = pytest.mark.usefixtures("bound_db_factory")
COLORS = ["white", "red", "green", "blue"]
SLOTS = ["closeup", "side", "back"]


@pytest.mark.parametrize("supports_4k", [True, False])
def test_pack_keeps_anchor_and_registers_independent_versions(tmp_path, monkeypatch, supports_4k):
    pm, root = seed_derivative_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    original = (root / "characters/阿岚.png").read_bytes()
    sizes = []

    class Generator:
        versions = VersionManager(root)

        async def generate_image_async(self, **kwargs):
            sizes.append(kwargs["image_size"])
            assert kwargs["aspect_ratio"] == "3:4"
            assert len(kwargs["reference_images"]) == 1
            await kwargs["before_submit"]()

            def commit():
                current = root / ("characters/views/" + kwargs["resource_id"] + ".png")
                current.parent.mkdir(parents=True, exist_ok=True)
                staged = current.with_suffix(".tmp.png")
                if supports_4k:
                    image = Image.new("RGB", (300, 400))
                    for i, color in enumerate(COLORS):
                        image.paste(Image.new("RGB", (150, 200), color), (i % 2 * 150, i // 2 * 200))
                else:
                    image = Image.new("RGB", (150, 200), COLORS[len(sizes)])
                image.save(staged)
                kwargs["commit_formal_output"](staged, current, {})

            await asyncio.to_thread(commit)

    async def resolve(*args, **kwargs):
        ctx = await fake_resolve_ctx(Generator(), image_resolution="2K")(*args, **kwargs)
        return replace(ctx, image_lane=replace(ctx.image, resolutions=("2K", "4K") if supports_4k else ("2K",)))

    monkeypatch.setattr(asset_view_tasks, "resolve_generation_context", resolve)
    payload = {"slots": SLOTS, "overwrite_existing": False}
    for _ in range(2):
        asyncio.run(asset_view_tasks.execute_view_task(True, "demo", "阿岚/base/closeup", payload))
    assert sizes == (["4K"] if supports_4k else ["2K"] * 3)
    assert original == (root / "characters/阿岚.png").read_bytes()
    for index, slot in enumerate(SLOTS, 1):
        view = AssetViewTarget("character", "阿岚", None, slot)
        with Image.open(root / view.path) as result:
            assert result.getpixel((20, 20)) == Image.new("RGB", (1, 1), COLORS[index]).getpixel((0, 0))
        assert VersionManager(root).get_current_version(view.resource_type, view.resource_id) == 1
        assert (
            ArtifactCurrencyResolver(root).compare(view.artifact_key, artifact_path=view.path).status
            == ArtifactStatus.CURRENT
        )


def test_pack_split_failure_rolls_back_all_four_states_together(tmp_path, monkeypatch):
    from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter

    pm, root = seed_derivative_project(tmp_path)
    use_project_manager(monkeypatch, pm)

    class Generator:
        versions = VersionManager(root)

        async def generate_image_async(self, **kwargs):
            await kwargs["before_submit"]()

            def commit():
                current = root / ("characters/views/" + kwargs["resource_id"] + ".png")
                current.parent.mkdir(parents=True, exist_ok=True)
                staged = current.with_suffix(".tmp.png")
                image = Image.new("RGB", (300, 400))
                for i, color in enumerate(COLORS):
                    image.paste(Image.new("RGB", (150, 200), color), (i % 2 * 150, i // 2 * 200))
                image.save(staged)
                kwargs["commit_formal_output"](staged, current, {})

            await asyncio.to_thread(commit)

    async def resolve(*args, **kwargs):
        ctx = await fake_resolve_ctx(Generator(), image_resolution="2K")(*args, **kwargs)
        return replace(ctx, image_lane=replace(ctx.image, resolutions=("2K", "4K")))

    real_callback = asset_view_tasks.view_commit_callback

    def failing_second_slot(*, target: AssetViewTarget, **kwargs):
        inner = real_callback(target=target, **kwargs)
        if target.view_slot != "side":
            return inner

        def fail(*_args, **_kwargs):
            raise RuntimeError("injected side slot failure")

        return fail

    monkeypatch.setattr(asset_view_tasks, "resolve_generation_context", resolve)
    monkeypatch.setattr(asset_view_tasks, "view_commit_callback", failing_second_slot)

    with pytest.raises(RuntimeError, match="injected side slot failure"):
        asyncio.run(
            asset_view_tasks.execute_view_task(
                True, "demo", "阿岚/base/closeup", {"slots": SLOTS, "overwrite_existing": False}
            )
        )

    assert not pm.load_project("demo")["characters"]["阿岚"].get("views")
    vm = VersionManager(root)
    manifest = ProjectArtifactManifestAdapter(root)
    for slot in SLOTS:
        view = AssetViewTarget("character", "阿岚", None, slot)
        assert not (root / view.path).exists()
        assert vm.get_current_version(view.resource_type, view.resource_id) == 0
        assert vm.get_versions(view.resource_type, view.resource_id)["versions"] == []
        assert manifest.get_entry(view.artifact_key) is None
    assert not list((root / "versions").rglob("*.png"))


def test_upload_restore_and_delete_view(tmp_path, monkeypatch):
    pm, root = seed_derivative_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(asset_views.router)
    app.include_router(versions.router)
    client = TestClient(app)
    url = "/projects/demo/characters/阿岚/views/side"
    view = AssetViewTarget("character", "阿岚", None, "side")
    history = f"/projects/demo/versions/character_views/{view.resource_id}"
    for color in [(60, 80, 90), (70, 90, 0)]:
        result = client.post(url + "/upload", files={"file": ("side.png", solid_png_bytes(color), "image/png")})
        assert result.status_code == 200, result.text
    assert len(client.get(history).json()["versions"]) == 2
    assert client.delete(url).status_code == 200
    assert not (root / view.path).exists()
    assert not any(row["is_current"] for row in client.get(history).json()["versions"])
    restored = client.post(history + "/restore/1")
    assert restored.status_code == 200, restored.text
    with Image.open(root / view.path) as image:
        assert image.getpixel((0, 0)) == (60, 80, 90)
    assert (
        ArtifactCurrencyResolver(root).compare(view.artifact_key, artifact_path=view.path).status
        == ArtifactStatus.CURRENT
    )


def test_edit_derivative_view_keeps_its_history_and_primary(tmp_path, monkeypatch):
    from server.services.tasks.image_edit_tasks import execute_image_edit_task
    from tests.fakes import use_generation_context
    from tests.integration.server.derivative_sheet_support import run_derivative_generation

    pm, root = seed_derivative_project(tmp_path)
    primary = run_derivative_generation(pm, root, monkeypatch)
    app = FastAPI()
    app.include_router(asset_views.router)
    client = TestClient(app)
    view = AssetViewTarget("character", "阿岚", "战斗装", "back")
    image = solid_png_bytes((20, 40, 80))
    result = client.post(
        "/projects/demo/characters/阿岚/views/back/upload?derivative=战斗装",
        files={"file": ("back.png", image, "image/png")},
    )
    assert result.status_code == 200, result.text
    edited = solid_png_bytes((60, 70, 90))

    class Generator:
        versions = VersionManager(root)

        async def generate_image_async(self, **kwargs):
            await kwargs["before_submit"]()

            def commit():
                staged = root / "edited.png"
                staged.write_bytes(edited)
                kwargs["commit_formal_output"](staged, root / view.path, {"source": kwargs["source"]})

            await asyncio.to_thread(commit)

    use_generation_context(monkeypatch, fake_resolve_ctx(Generator()))
    asyncio.run(
        execute_image_edit_task(
            "demo", view.resource_id, {"resource_type": "character_view", "prompt": "correct the sleeve"}
        )
    )
    assert (root / view.path).read_bytes() == edited
    assert (root / "characters/derivatives/阿岚/战斗装.png").read_bytes() == primary
    assert VersionManager(root).get_current_version(view.resource_type, view.resource_id) == 2
    assert (
        ArtifactCurrencyResolver(root).compare(view.artifact_key, artifact_path=view.path).status
        == ArtifactStatus.CURRENT
    )
