"""剧本输入认领覆盖四种骨架，保留所有创作内容。"""

import json

import pytest

from lib.artifacts.artifact_input_claims import assert_artifact_input_claims_usable, resolve_usable_episode_script_input
from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION


@pytest.mark.parametrize(
    ("kind", "identity", "edit"),
    [
        ("segments", {"segment_id": "E1S01"}, {"characters_in_segment": ["Alice"]}),
        ("scenes", {"scene_id": "E1S01"}, {"utterances": [{"kind": "dialogue", "speaker": "Alice", "text": "等我"}]}),
        ("shots", {"shot_id": "E1S01"}, {"end_frame_image": "end_frames/E1S01.png"}),
        ("video_units", {"unit_id": "E1U01"}, {"references": [{"type": "character", "name": "Alice"}]}),
    ],
)
def test_script_input_ignores_only_writebacks_during_selection_and_recheck(tmp_path, kind, identity, edit):
    relative = "scripts/episode_1.json"
    project = {"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "episodes": [{"episode": 1, "script_file": relative}]}
    path = tmp_path / relative
    path.parent.mkdir()
    loaded = {"episode": 1, kind: [identity]}
    outputs = {"video_clip": "videos/first.mp4"}
    item = {**identity, "generated_assets": outputs}
    current = {"episode": 1, kind: [item]}
    path.write_text(json.dumps(current), encoding="utf-8")
    ArtifactManifest(ProjectArtifactManifestAdapter(tmp_path)).register(
        ArtifactKey.episode_script(1),
        artifact_path=relative,
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={}),
    )

    selected = resolve_usable_episode_script_input(
        project_path=tmp_path, project=project, script=loaded, script_filename=relative
    )
    outputs.update(narration_audio="audio/first.wav", status="completed")
    path.write_text(json.dumps(current, indent=2, sort_keys=True), encoding="utf-8")
    assert_artifact_input_claims_usable(tmp_path, project, [selected.claim])

    item.update(edit)
    path.write_text(json.dumps(current), encoding="utf-8")
    with pytest.raises(ValueError, match="formal artifact input changed since it was selected"):
        assert_artifact_input_claims_usable(tmp_path, project, [selected.claim])
