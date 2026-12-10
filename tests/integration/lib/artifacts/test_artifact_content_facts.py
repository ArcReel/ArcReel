"""视频与音频产物登记时记下正式文件自身的内容事实：内容指纹、字节数与纳秒 mtime。"""

import json
from pathlib import Path

import pytest

from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestError,
    ProjectArtifactManifestAdapter,
)

Registered = tuple[Path, ArtifactKey, str]


def _register_video(project: Path, key: ArtifactKey, artifact_path: str, content: bytes) -> None:
    artifact = project / artifact_path
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(content)
    ArtifactManifest(ProjectArtifactManifestAdapter(project)).register_descriptor(
        key,
        artifact_path=artifact_path,
        basis=ArtifactBasisDescriptor.from_basis(
            ArtifactBasis.build("artifact-components/video", kind_version=1, inputs={"label": "v"})
        ),
    )


def test_rekey_keeps_the_content_facts_of_the_moved_claim(tmp_path: Path) -> None:
    source = ArtifactKey.episode_video(1, "E1S01")
    target = ArtifactKey.episode_video(2, "E1S01")
    _register_video(tmp_path, source, "videos/scene_E1S01.mp4", b"video-bytes")
    adapter = ProjectArtifactManifestAdapter(tmp_path)
    before = adapter.get_entry(source)
    assert before is not None
    assert before.content is not None
    (tmp_path / "videos" / "scene_E1S01.mp4").rename(tmp_path / "videos" / "scene_E2S01.mp4")

    ArtifactManifest(adapter).plan_entry_rekey(
        source,
        target,
        artifact_path_rewrites={"videos/scene_E1S01.mp4": "videos/scene_E2S01.mp4"},
    ).commit()

    moved = adapter.get_entry(target)
    assert moved is not None
    assert moved.artifact_path == "videos/scene_E2S01.mp4"
    assert moved.content == before.content


@pytest.mark.parametrize(
    "facts",
    [
        {"content_digest": "a" * 64},
        {"content_digest": "A" * 64, "content_size": 1, "content_mtime_ns": 1},
        {"content_digest": "a" * 64, "content_size": True, "content_mtime_ns": 1},
        {"content_digest": "a" * 64, "content_size": -1, "content_mtime_ns": 1},
        {"content_digest": "a" * 64, "content_size": 1, "content_mtime_ns": 1.5},
    ],
    ids=["partial", "uppercase-digest", "bool-size", "negative-size", "float-mtime"],
)
def test_manifest_rejects_malformed_content_facts(tmp_path: Path, facts: dict[str, object]) -> None:
    key = ArtifactKey.episode_video(1, "E1S01")
    _register_video(tmp_path, key, "videos/scene_E1S01.mp4", b"video-bytes")
    manifest_path = tmp_path / MANIFEST_FILENAME
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    entry = payload["entries"][key.encode()]
    for field in ("content_digest", "content_size", "content_mtime_ns"):
        entry.pop(field)
    entry.update(facts)
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ArtifactManifestError):
        ProjectArtifactManifestAdapter(tmp_path).get_entry(key)
