"""Shared image quality defaults for OpenAI and OpenRouter, independent of the SDK."""

OPENAI_IMAGE_QUALITY_MAP: dict[str, str] = {
    "512px": "low",
    "1K": "medium",
    "2K": "high",
    "4K": "high",
}

_QUALITY_MAP_CI = {k.lower(): v for k, v in OPENAI_IMAGE_QUALITY_MAP.items()}


def quality_for(image_size: str | None) -> str | None:
    return _QUALITY_MAP_CI.get(image_size.strip().lower()) if image_size else None
