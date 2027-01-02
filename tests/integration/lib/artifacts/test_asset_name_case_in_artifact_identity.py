"""资产名与衍生名判重不区分大小写，产物身份与依据仍用名字原样的大小写：判重口径不进入清单键与依据摘要。"""

import json
from pathlib import Path

from lib.artifacts.artifact_activation import plan_artifact_target_state
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION


def test_an_asset_sheet_key_and_basis_digest_use_the_name_as_written(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "demo"
    (project_dir / "characters").mkdir(parents=True)
    (project_dir / "characters" / "Alice.png").write_bytes(b"\x89PNG alice sheet")
    project = {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "title": "demo",
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "aspect_ratio": "9:16",
        "style": "Anime",
        "style_description": "cinematic",
        "episodes": [],
        "characters": {"Alice": {"description": "Heroine", "character_sheet": "characters/Alice.png"}},
    }
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    plan = plan_artifact_target_state(project_dir)

    assert dict(plan.entries) == {
        ArtifactKey.asset_sheet("character", "Alice"): ArtifactManifestEntry(
            artifact_path="characters/Alice.png",
            basis_digest="sha256-v1:e8b260ebd581747ab430a2a33ad9c7ec1c79e0e0b48f77b13b5840fae8cee879",
        )
    }
    assert ArtifactKey.asset_sheet("character", "Alice").encode() == (
        "artifact-key-v1:WyJhc3NldC1zaGVldCIsImNoYXJhY3RlciIsIkFsaWNlIl0"
    )


def test_a_derivative_sheet_key_and_basis_digest_use_the_name_as_written(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "demo"
    (project_dir / "characters" / "derivatives" / "Alice").mkdir(parents=True)
    (project_dir / "characters" / "Alice.png").write_bytes(b"\x89PNG alice sheet")
    (project_dir / "characters" / "derivatives" / "Alice" / "Coat.png").write_bytes(b"\x89PNG alice coat sheet")
    project = {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "title": "demo",
        "content_mode": "narration",
        "generation_mode": "storyboard",
        "aspect_ratio": "9:16",
        "style": "Anime",
        "style_description": "cinematic",
        "episodes": [],
        "characters": {
            "Alice": {
                "description": "Heroine",
                "character_sheet": "characters/Alice.png",
                "derivatives": {
                    "Coat": {
                        "description": "Wears a red coat",
                        "character_sheet": "characters/derivatives/Alice/Coat.png",
                    }
                },
            }
        },
    }
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    plan = plan_artifact_target_state(project_dir)

    key = ArtifactKey.asset_sheet("character", "Alice/Coat")
    assert plan.entries[key] == ArtifactManifestEntry(
        artifact_path="characters/derivatives/Alice/Coat.png",
        basis_digest="sha256-v1:f8c54a3e3df9864f8b99dc700eb4b345928686aa0d90df1dfe025101af52ba39",
    )
    assert key.encode() == "artifact-key-v1:WyJhc3NldC1zaGVldCIsImNoYXJhY3RlciIsIkFsaWNlL0NvYXQiXQ"
