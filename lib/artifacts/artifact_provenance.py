"""Canonical direct-input bases for structured content artifacts.

These builders intentionally accept the full project mapping but project only formal
content semantics. Execution configuration does not participate in the currency of an
existing structured artifact.
"""

from collections.abc import Mapping

from lib.artifacts.artifact_manifest import ArtifactBasis

_STRUCTURED_CONTENT_MODES = frozenset({"narration", "drama", "ad"})
_GENERATION_MODES = frozenset({"storyboard", "reference_video"})
_DEFAULT_SOURCE_LANGUAGE = "中文"
_OVERVIEW_FIELDS = ("synopsis", "genre", "theme")

EPISODE_SCRIPT_BASIS_KIND = "structured-content/episode-script"


def build_episode_script_basis(*, project: Mapping[str, object]) -> ArtifactBasis:
    """Preserve the versioned basis of existing scripts across the workflow upgrade."""
    content_mode, generation_mode = _content_axes(project)
    return ArtifactBasis.build(
        EPISODE_SCRIPT_BASIS_KIND,
        kind_version=3,
        inputs={
            "content_mode": content_mode,
            "generation_mode": generation_mode,
            "prompt_context": project_episode_script_prompt_inputs(project),
        },
    )


def project_episode_script_prompt_inputs(project: Mapping[str, object]) -> dict[str, object]:
    """Project the persisted project fields rendered into script prompts.

    Provider/model capabilities and one-shot user instructions are execution
    inputs, not durable project state. Asset order is retained because the
    prompt renders mappings in insertion order; changing that order changes the
    exact provider input even though JSON object equality would not.
    """

    content_mode, generation_mode = _content_axes(project)
    overview = _mapping_or_empty(project.get("overview"))
    aspect_ratio = project.get("aspect_ratio")
    if not isinstance(aspect_ratio, str):
        aspect_ratio = "9:16" if content_mode in {"ad", "narration"} else "16:9"
    target_language = project.get("source_language") or _DEFAULT_SOURCE_LANGUAGE
    if not isinstance(target_language, str):
        raise ValueError("episode script source_language must be a string or null")

    return {
        "overview": {field: overview.get(field, "") for field in (*_OVERVIEW_FIELDS, "world_setting")},
        "style": _optional_string(project.get("style"), "style"),
        "style_description": _optional_string(project.get("style_description"), "style_description"),
        "aspect_ratio": aspect_ratio,
        "target_language": target_language,
        "characters": _project_prompt_authoring_assets(project.get("characters"), generation_mode=generation_mode),
        "scenes": _project_prompt_authoring_assets(project.get("scenes"), generation_mode=generation_mode),
        **(
            {
                "products": _project_prompt_authoring_assets(project.get("products"), generation_mode=generation_mode),
                "target_duration": project.get("target_duration"),
            }
            if content_mode == "ad"
            else {}
        ),
        "props": _project_prompt_authoring_assets(project.get("props"), generation_mode=generation_mode),
    }


def _mapping_or_empty(value: object) -> Mapping[object, object]:
    return value if isinstance(value, Mapping) else {}


def _optional_string(value: object, field: str) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")
    return value


def _project_prompt_authoring_assets(value: object, *, generation_mode: str) -> list[dict[str, object]]:
    """Project the ordered name/description pairs rendered by prompt_authoring builders."""

    result: list[dict[str, object]] = []
    for raw_name, raw in _mapping_or_empty(value).items():
        if not isinstance(raw_name, str):
            raise ValueError("episode script asset names must be strings")
        data = raw if isinstance(raw, Mapping) else {}
        description = data.get("description")
        if generation_mode == "reference_video":
            rendered_description: object = description if "description" in data else ""
        else:
            rendered_description = description.strip() if isinstance(description, str) and description.strip() else ""
        result.append({"name": raw_name, "description": rendered_description})
    return result


def _content_axes(project: Mapping[str, object]) -> tuple[str, str]:
    content_mode = project.get("content_mode")
    if not isinstance(content_mode, str) or content_mode not in _STRUCTURED_CONTENT_MODES:
        raise ValueError(f"structured content basis does not support content_mode: {content_mode!r}")
    generation_mode = project.get("generation_mode")
    if not isinstance(generation_mode, str) or generation_mode not in _GENERATION_MODES:
        raise ValueError(f"unsupported generation_mode: {generation_mode!r}")
    return content_mode, generation_mode
