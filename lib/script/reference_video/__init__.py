from lib.script.reference_video.duration_migration import (
    migrate_script_unit_durations,
    migrate_unit_durations,
)
from lib.script.reference_video.errors import ProviderUnsupportedFeatureError
from lib.script.reference_video.prompt_render import (
    RenderedUnitPrompt,
    render_unit_prompt,
    resolve_reference_audio_paths,
)
from lib.script.reference_video.script_preview import (
    ScriptPreview,
    VoiceBindings,
    build_script_preview,
    derive_utterances,
    derive_voice_bindings,
)
from lib.script.reference_video.text_parser import (
    derive_references_from_text,
    extract_mentions,
    line_speech_marks,
    render_mentions_as_subjects,
    resolve_references,
)
from lib.script.reference_video.units import (
    find_reference_unit,
    reference_video_bucket,
)

__all__ = [
    "ProviderUnsupportedFeatureError",
    "RenderedUnitPrompt",
    "ScriptPreview",
    "VoiceBindings",
    "build_script_preview",
    "derive_references_from_text",
    "derive_utterances",
    "derive_voice_bindings",
    "extract_mentions",
    "find_reference_unit",
    "line_speech_marks",
    "migrate_script_unit_durations",
    "migrate_unit_durations",
    "reference_video_bucket",
    "render_mentions_as_subjects",
    "render_unit_prompt",
    "resolve_reference_audio_paths",
    "resolve_references",
]
