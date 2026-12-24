import asyncio

import pytest

from lib.artifacts.visual_artifact_provenance import project_basis_style_description
from lib.project.project_manager import ProjectManager
from lib.prompts.prompt_builders import render_storyboard_image_prompt
from server.services.project.project_settings_patch import patch_project_settings


@pytest.mark.parametrize(
    ("changes", "description"),
    [
        ({"clear_style_image": True}, "纸张纹理"),
        ({"clear_style_image": True, "style_description": "淡彩"}, "淡彩"),
        ({"clear_style_image": True, "style_description": ""}, ""),
        ({"style_template_id": "live_premium_drama"}, None),
    ],
)
async def test_custom_style_without_reference(tmp_path, changes, description):
    def prepare():
        manager = ProjectManager(tmp_path)
        manager.create_project("demo")
        image = manager.get_project_path("demo") / "style_reference.png"
        manager.create_project_metadata(
            "demo", "Demo", "", "drama", extras={"style_image": image.name, "style_description": "纸张纹理"}
        )
        image.write_bytes(b"reference")
        return manager, image

    manager, image = await asyncio.to_thread(prepare)
    result = await patch_project_settings(manager=manager, project_name="demo", patch=changes)
    project = result.project
    assert "style_image" not in project
    assert not await asyncio.to_thread(image.exists)
    assert project.get("style_description") == description
    if description:
        assert project_basis_style_description(project) == description
        assert description in render_storyboard_image_prompt("湖面", style="", style_description=description)
    elif "style_template_id" in changes:
        assert project["style_template_id"] == changes["style_template_id"]
        assert project["style"]
