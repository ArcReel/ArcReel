"""分镜提示词预览和视频提交按同一顺序绑定实际可用的角色音频。"""

from dataclasses import replace
from pathlib import Path
from typing import Any

from lib.script.reference_video.execution_checkpoint import ProviderMediaInput, speaker_audio_inputs
from lib.script.reference_video.prompt_render import resolve_reference_audio_paths
from lib.script.reference_video.script_preview import derive_utterances, derive_voice_bindings
from lib.script.reference_video.voice_settings import VoiceRenderSettings


def storyboard_voice_inputs(
    project: dict[str, Any], project_path: Path, content_mode: str, prompt: object, settings: VoiceRenderSettings
) -> tuple[dict[str, Any] | None, tuple[ProviderMediaInput, ...], list[dict[str, Any]]]:
    if content_mode not in ("drama", "ad") or settings.is_silent:
        return None, (), []
    characters = project.get("characters")
    if not characters or settings.voice_consistency != "native" or not isinstance(prompt, str):
        return characters, (), []
    paths = resolve_reference_audio_paths(project, project_path)
    utterances, _ = derive_utterances(prompt)
    bindings = derive_voice_bindings(utterances, characters, replace(settings, audio_ready=paths))
    return characters, speaker_audio_inputs(bindings.audio_speakers, paths), bindings.warnings
