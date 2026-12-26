"""项目风格字段进入提示词前的统一归一化。

资产图、分镜图、宫格与参考生视频共用 :func:`normalize_style_value`：首尾空白去掉，非字符串（外部
编辑写坏的 ``project.json``、显式 null）按空处理，避免输出只含空白的声明行。
产物依据按各自口径记录原始值，不经过这里。
"""

IMAGE_EXCLUSIONS = "水印、多余文字、Logo"
VIDEO_AVOID = "Avoid: BGM、文字字幕、水印、Logo"
PRODUCT_FIDELITY = "logo、文字、配色、材质、比例与结构不得改变或臆造"


def normalize_style_value(value: object) -> str:
    """``style`` / ``style_description`` 渲染用的取值。"""
    return value.strip() if isinstance(value, str) else ""


def media_style_lines(style: object, description: object) -> list[str]:
    return [
        f"{label}: {text}"
        for label, value in (("Style", style), ("Visual style", description))
        if (text := normalize_style_value(value))
    ]
