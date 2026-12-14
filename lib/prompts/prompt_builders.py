"""图像 / 视频 / 资产 prompt 的统一真相源。

WebUI（server/services/tasks/generation_tasks.py）和 Skill（agent_runtime_profile/.agents/skills/generate-assets）
都从这里取最终 prompt 文本，确保入口一致、不漂移。

资产图与分镜图的系统包装由内置模版渲染；本模块提供分镜图的渲染出口，把投影与「图N」编号作为槽位值装配。
反向提示词写在正文末尾的 Avoid 键，不使用 backend 的 negative_prompt 参数通道。
"""

from collections.abc import Sequence

from lib.prompts.prompt_style import normalize_style_value
from lib.prompts.prompt_templates.builtin import builtin_templates
from lib.prompts.prompt_utils import (
    require_image_prompt,
    yaml_section,
)
from lib.prompts.reference_image_numbering import (
    REFERENCE_IMAGES_KEY,
    ReferenceImageSlot,
    reference_images_declaration,
    render_reference_mentions,
)


def _asset_prompt(asset_type: str, name: str, description: str, style: str = "", style_description: str = "") -> str:
    return builtin_templates.render(
        "asset/sheet",
        asset_type=asset_type,
        name=name,
        description=description,
        style=normalize_style_value(style),
        style_description=normalize_style_value(style_description),
    )


def build_character_prompt(name: str, description: str, style: str = "", style_description: str = "") -> str:
    """角色资产图（三视图 16:9）。"""
    return _asset_prompt("character", name, description, style, style_description)


def build_character_derivative_prompt(description: str) -> str:
    """只改描述到的外观，其余版式与外观保留本体资产图。"""
    return _asset_prompt("character_derivative", "", description)


def build_scene_prompt(name: str, description: str, style: str = "", style_description: str = "") -> str:
    """无人场景资产图。"""
    return _asset_prompt("scene", name, description, style, style_description)


def build_prop_prompt(name: str, description: str, style: str = "", style_description: str = "") -> str:
    """道具资产图。"""
    return _asset_prompt("prop", name, description, style, style_description)


def build_product_prompt(name: str, description: str, style: str = "", style_description: str = "") -> str:
    """忠实于实拍参考的商品资产图，风格变体为空。"""
    return _asset_prompt("product", name, description, style, style_description)


def render_storyboard_image_prompt(
    image_prompt: object,
    *,
    style: str = "",
    style_description: str = "",
    references: Sequence[ReferenceImageSlot] = (),
) -> str:
    """分镜图最终提示词文本的唯一出口。

    项目风格、实际参考图编号和负向约束只在发送时加入，保存的正文保留原始 mention。
    """
    projected = require_image_prompt(image_prompt)
    normalized_style = normalize_style_value(style)
    normalized_description = normalize_style_value(style_description)
    declaration = reference_images_declaration(references)

    return builtin_templates.render(
        "storyboard/image",
        style=normalized_style,
        style_description=normalized_description,
        reference_images=yaml_section({REFERENCE_IMAGES_KEY: declaration}) if declaration else "",
        text_body=render_reference_mentions(projected, references),
    )
