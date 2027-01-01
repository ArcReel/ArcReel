"""不依赖生产枚举的第一集分镜产物认领。"""

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry


def item_claims(resource_id: str) -> dict[ArtifactKey, ArtifactManifestEntry]:
    digest = f"sha256-v1:{'a' * 64}"
    paths = {
        ArtifactKey.episode_storyboard(1, resource_id): f"storyboards/scene_{resource_id}.png",
        ArtifactKey.episode_video(1, resource_id): f"videos/scene_{resource_id}.mp4",
        ArtifactKey.episode_audio(1, resource_id): f"audio/segment_{resource_id}.wav",
        ArtifactKey.episode_subtitle(1, resource_id, "post_production"): f"subtitles/{resource_id}.json",
        ArtifactKey.episode_subtitle(1, resource_id, "use_tts"): f"subtitles/{resource_id}-tts.json",
        ArtifactKey.episode_presentation(1, resource_id, "post_production"): f"output/{resource_id}.json",
        ArtifactKey.episode_presentation(1, resource_id, "use_tts"): f"output/{resource_id}-tts.json",
    }
    return {key: ArtifactManifestEntry(artifact_path=path, basis_digest=digest) for key, path in paths.items()}
