IMAGE_EXCLUSIONS = "水印、多余文字、Logo"
VIDEO_AVOID = "Avoid: BGM、文字字幕、水印、Logo"
PRODUCT_FIDELITY = "logo、文字、配色、材质、比例与结构不得改变或臆造"


def audio_reference_instruction(number: int) -> str:
    return f"台词音色参考 @音频{number}，只取音色、语速与情绪，台词以正文为准"


def normalize_style_value(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def media_style_lines(style: object, description: object) -> list[str]:
    return [
        f"{label}: {text}"
        for label, value in (("Style", style), ("Visual style", description))
        if (text := normalize_style_value(value))
    ]
