"""资产图与分镜图的最终请求正文。"""

from collections.abc import Sequence

from lib.prompts.prompt_utils import (
    IMAGE_EXCLUSIONS,
    PRODUCT_FIDELITY,
    media_style_lines,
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
    parts = (
        []
        if asset_type in ("product", "character_derivative", "scene_derivative")
        else ["\n".join(media_style_lines(style, style_description))]
    )
    match asset_type:
        case "character":
            parts.extend(
                [
                    f"角色「{name}」的资产图。",
                    description,
                    "竖版 3:4 高清正面全身像，角色自然站立，头顶到脚底完整入画，单人居中，纯白摄影棚背景。",
                    "清晰呈现面部特征、毛发或发型、服装细节、身体比例与配饰，忠实于设定，不添加文字或分格。",
                ]
            )
        case "character_derivative":
            parts.extend(
                [
                    description,
                    "只按描述改变服装或外观，保持原图的版式、构图、姿势、比例、取景与背景不变；除上述变化外，角色的面部与头部特征、毛发或发型、体型及原图和设定中已有的其余外观特征一律保持一致，不凭空增补未设定的细节。",
                ]
            )
        case "scene_derivative":
            parts.extend(
                [
                    description,
                    "描绘参考图中的同一物理场景，延续其建筑风格、环境要素、材质和美术风格。机位视角、取景构图、透视关系、光照和时段均以上述描述为准，未提及的部分沿用参考图。",
                    "单张环境镜头，画面中没有人物出镜。",
                ]
            )
        case "scene":
            parts.extend(
                [
                    f"场景「{name}」的资产图。",
                    description,
                    "单张环境全景建立镜头。",
                    "画面中没有人物出镜。",
                ]
            )
        case "prop":
            parts.extend(
                [
                    f"道具「{name}」的资产图。",
                    description,
                    "单张道具资产图，纯净浅灰背景。",
                ]
            )
        case "product":
            parts.extend(
                [
                    f"商品「{name}」的标准资产图。",
                    description,
                    "单张商品资产图，纯净浅灰背景、均匀棚拍布光。",
                    f"商品外观必须忠实于参考图中的真实商品：{PRODUCT_FIDELITY}。参考图中的手部、模特及其他出镜人物一律不保留，画面只呈现商品本体；包装上印刷的人像图案属于商品外观，须原样保留。",
                ]
            )
        case _:
            raise ValueError(asset_type)
    people = "" if asset_type in ("character", "character_derivative") else "出镜人物、"
    parts.append(f"Avoid: {people}{IMAGE_EXCLUSIONS}")
    return "\n\n".join(filter(None, parts))


def build_character_prompt(name: str, description: str, style: str = "", style_description: str = "") -> str:
    """角色正面全身设定图。"""
    return _asset_prompt("character", name, description, style, style_description)


_CHARACTER_ANGLES = {
    "closeup": "正脸特写，取景包含头部与双肩，五官清晰",
    "side": "90° 正侧面全身像，头脚完整入画",
    "back": "正背面全身像，背对镜头，头脚完整入画",
}
_VIEW_CONSISTENCY = "严格保持参考图中的面部、发型、服装、配饰与身体比例一致。纯白背景，无文字、标签或水印。"


def build_asset_view_prompt(asset_type: str, view_slot: str, name: str, description: str) -> str:
    if asset_type != "character" or view_slot not in _CHARACTER_ANGLES:
        raise ValueError(f"Unsupported view: {asset_type}/{view_slot}")
    return f"角色「{name}」{description}。竖版 3:4 单张{_CHARACTER_ANGLES[view_slot]}。{_VIEW_CONSISTENCY}"


def build_character_view_pack_prompt(name: str, description: str) -> str:
    return (
        f"角色「{name}」{description}。竖版 3:4，4K，2×2 等分四格，每格 3:4，仅用细白色实线分隔。"
        f"左上：与参考图一致的正面全身像。右上：{_CHARACTER_ANGLES['closeup']}。"
        f"左下：{_CHARACTER_ANGLES['side']}。右下：{_CHARACTER_ANGLES['back']}。{_VIEW_CONSISTENCY}"
    )


def build_character_derivative_prompt(description: str) -> str:
    """只改描述到的外观，其余版式与外观保留本体资产图。"""
    return _asset_prompt("character_derivative", "", description)


def build_scene_derivative_prompt(description: str) -> str:
    return _asset_prompt("scene_derivative", "", description)


def build_derivative_prompt(asset_type: str, description: str) -> str:
    return {"character": build_character_derivative_prompt, "scene": build_scene_derivative_prompt}[asset_type](
        description
    )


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
    body = render_reference_mentions(projected, references)
    lines = [line for line in media_style_lines(style, style_description) if f"\n{line}\n" not in f"\n{body}\n"]
    seen = f"\n{body}\n" + "\n".join(lines) + "\n"
    if declaration := reference_images_declaration(references):
        reference_line = yaml_section({REFERENCE_IMAGES_KEY: declaration})
        if f"\n{reference_line}\n" not in seen:
            lines.append(reference_line)
    avoid = f"Avoid: {IMAGE_EXCLUSIONS}"
    parts = ["\n".join(lines), body]
    if f"\n{avoid}\n" not in seen:
        parts.append(avoid)
    return "\n\n".join(filter(None, parts))
