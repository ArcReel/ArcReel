from typing import Any


def endpoint_entry(slug: str, name: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "type": "endpoint",
        "slug": slug,
        "path": f"endpoints/{slug}/definition.json",
        "name": name or slug,
        "author": "someone",
        "version": "1.0.0",
        "media_type": "video",
        **extra,
    }
