"""Grid prompt builder for grid-image-to-video feature.

参考图与分镜图同一口径：prompt 首行为 ``Reference_Images`` 类型声明，各格正文里的 ``@[登记名]``
按最终参考图列表的序位换成「图N」（见 :mod:`lib.prompts.reference_image_numbering`）。
"""

from collections.abc import Mapping, Sequence
from math import gcd

from lib.prompts.prompt_utils import IMAGE_EXCLUSIONS, media_style_lines
from lib.prompts.reference_image_numbering import (
    ReferenceImageSlot,
    reference_images_declaration,
    render_reference_mentions,
)
from lib.references.subject_references import normalize_reference_views


def pending_grid_prompt_ids(scenes: Sequence[Mapping[str, object]], id_field: str) -> list[str]:
    """一张联合图里提示词待生成（``None``）或为空的格子 id，按剧本顺序。

    联合图的提示词由每格的 ``image_prompt`` 拼成，任一格缺失整张图都出不了；REST 路由与
    Agent 工具在入队计费前共用这一判定。
    """

    return [str(scene.get(id_field)) for scene in scenes if not scene.get("image_prompt")]


def project_grid_image_prompt(image_prompt: object) -> str:
    if not isinstance(image_prompt, str):
        raise ValueError("grid image_prompt must be a string")
    return image_prompt


def _extract_image_desc(scene: dict, references: Sequence[ReferenceImageSlot] = ()) -> str:
    return render_reference_mentions(
        project_grid_image_prompt(scene.get("image_prompt", "")),
        references,
        reference_views=normalize_reference_views(scene.get("reference_views")),
    )


def _compute_panel_aspect(grid_aspect_ratio: str, rows: int, cols: int) -> str:
    """从整体宫格比例推算单格比例。

    例：grid 4:3, 3行2列 → panel (4/2):(3/3) = 2:1
    """
    gw, gh = (int(x) for x in grid_aspect_ratio.split(":"))
    pw = gw * rows
    ph = gh * cols
    g = gcd(pw, ph)
    return f"{pw // g}:{ph // g}"


def build_grid_prompt(
    *,
    scenes: list[dict],
    id_field: str,
    rows: int,
    cols: int,
    style: str,
    style_description: str,
    aspect_ratio: str = "16:9",
    grid_aspect_ratio: str | None = None,
    references: Sequence[ReferenceImageSlot] = (),
) -> str:
    """Render each shot's opening image in row-major order."""
    total = rows * cols
    n_scenes = len(scenes)
    if n_scenes > total:
        raise ValueError(f"分镜数 {n_scenes} 超过 {rows}×{cols} 宫格的画格数 {total}，分组应先切块再构建 prompt")

    effective_grid_ar = grid_aspect_ratio or aspect_ratio
    panel_aspect_ratio = _compute_panel_aspect(effective_grid_ar, rows, cols)
    parts = []
    if declaration := reference_images_declaration(references):
        parts.append(f"Reference_Images: {declaration}")
    parts.append(f"""你是一位专业的分镜画师。请严格按照 {rows}×{cols} 宫格布局生成一张包含恰好 {total} 个等大画格的联合图。

【布局要求】
- 恰好 {rows} 行 {cols} 列，共 {total} 个画格，阅读顺序：从左到右，从上到下
- 整体图片比例：{effective_grid_ar}
- 每个画格比例：{panel_aspect_ratio}，所有画格大小完全相同
- 各格只画本镜的起始画面，相邻画格之间用等宽、同色的细实线分隔，分隔线贯穿整行或整列
- 不得合并画格、不得遗漏画格、不得错位排列
- 所有画格保持一致的角色外观、光线和色彩风格""")
    cells = ["【各格内容】"]
    for index in range(total):
        label = f"格{index}（row{index // cols + 1} col{index % cols + 1}）"
        if index >= n_scenes:
            cells.append(label + "空占位：纯灰色背景，无任何内容")
        else:
            scene = scenes[index]
            cells.append(f"{label}{scene.get(id_field, '')}：")
            cells.append(f"  {_extract_image_desc(scene, references)}")
    parts.append("\n".join(cells))
    if lines := media_style_lines(style, style_description):
        parts.append("\n".join(lines))
    parts.append(f"Avoid: {IMAGE_EXCLUSIONS}、外边框、宽分隔带、合并 / 缺失 / 错位的画格、连续全景（非分格）")
    return "\n\n".join(parts)
