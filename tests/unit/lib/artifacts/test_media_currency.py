"""Visual bases recorded with the pre-migration renderers at 1d8be6fcf."""

from pathlib import Path

from lib.artifacts.artifact_manifest import (
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactStatus,
    InMemoryArtifactManifestAdapter,
)
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD, matching_grid_basis
from lib.artifacts.version_manager import KEPT_SHEET_BASIS_DIGEST
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    build_asset_sheet_visual_basis,
    build_grid_composite_visual_basis,
    build_reference_video_artifact_visual_basis,
    build_storyboard_image_visual_basis,
    build_storyboard_video_artifact_visual_basis,
)
from lib.prompts.style_templates import resolve_template_prompt


def _bases():
    style = resolve_template_prompt("live_cinematic_ancient")
    yield (
        ArtifactKey.asset_sheet("character", "甲"),
        build_asset_sheet_visual_basis(
            asset_type="character",
            asset_id="甲",
            description="剑客",
            style=style,
            style_description="冷光",
            aspect_ratio="16:9",
        ),
    )
    yield (
        ArtifactKey.episode_storyboard(1, "E1S01"),
        build_storyboard_image_visual_basis(resource_id="E1S01", image_prompt="雨夜", style=style, aspect_ratio="16:9"),
    )
    yield (
        ArtifactKey.episode_grid(1, "G1"),
        build_grid_composite_visual_basis(
            group_id="G1",
            members=[GridStoryboardVisual("E1S01", "雨夜", "推镜"), GridStoryboardVisual("E1S02", "破晓", "拉远")],
            rows=2,
            columns=2,
            style=style,
            grid_aspect_ratio="16:9",
        ),
    )
    yield (
        ArtifactKey.episode_video(1, "E1S01"),
        build_storyboard_video_artifact_visual_basis(
            resource_id="E1S01",
            visual_prompt="推镜",
            storyboard_image=Path("storyboards/E1S01.png"),
            storyboard_image_digest="a" * 64,
            end_frame_image=None,
            aspect_ratio="16:9",
        ),
    )
    yield (
        ArtifactKey.episode_video(2, "E2U01"),
        build_reference_video_artifact_visual_basis(
            unit={"unit_id": "E2U01", "text": "月升"}, request_assets=[], style=style, aspect_ratio="16:9"
        ),
    )


def test_existing_media_remains_current():
    registered = {
        "artifact-key-v1:WyJhc3NldC1zaGVldCIsImNoYXJhY3RlciIsIueUsiJd": "sha256-v1:d5271ad8b82055065831aa5bc949df8ed70bb2c7c3ed7eed2c2a5513445b4bc0",
        "artifact-key-v1:WyJlcGlzb2RlLXN0b3J5Ym9hcmQiLDEsIkUxUzAxIl0": "sha256-v1:2d4aff095bde767ead98ef22816255ad96811168d38005230547af32d2c1589e",
        "artifact-key-v1:WyJlcGlzb2RlLWdyaWQiLDEsIkcxIl0": "sha256-v1:2ab60a6aefb5d50915c6bb602f42e28bca1ed4314d50b0bb3cca3de1a408eae1",
        "artifact-key-v1:WyJlcGlzb2RlLXZpZGVvIiwxLCJFMVMwMSJd": "sha256-v1:ce6b6201963c47205838d5a074e1f57adac2726b89e9bec2207a7381b7d866fc",
        "artifact-key-v1:WyJlcGlzb2RlLXZpZGVvIiwyLCJFMlUwMSJd": "sha256-v1:beccaa8299e6d1ca0b7f5b9d217a9eb1e95874ccf48518c0bf919757d68cfad6",
    }
    for key, basis in _bases():
        path = "media/file"
        adapter = InMemoryArtifactManifestAdapter(artifacts={path})
        adapter.put_entry(key, ArtifactManifestEntry(artifact_path=path, basis_digest=registered[key.encode()]))
        if key == ArtifactKey.episode_grid(1, "G1"):
            saved = {
                "kind": "artifact-visual/grid-composite",
                "kind_version": 1,
                "digest": registered[key.encode()],
                "inputs": {
                    "group_id": "G1",
                    "cells": [
                        {"cell_index": 0, "resource_id": "E1S01", "image_prompt": "雨夜", "transition": None},
                        {
                            "cell_index": 1,
                            "resource_id": "E1S02",
                            "image_prompt": "破晓",
                            "transition": {"from_resource_id": "E1S01", "action": "推镜"},
                        },
                    ],
                    "layout": {"rows": 2, "columns": 2, "grid_aspect_ratio": "16:9"},
                    "style": resolve_template_prompt("live_cinematic_ancient"),
                    "references": [],
                },
            }
            basis = matching_grid_basis(basis, "grids", "G1", {IMAGE_ARTIFACT_BASIS_FIELD: saved})
        assert ArtifactManifest(adapter).compare(key, artifact_path=path, basis=basis).status is ArtifactStatus.CURRENT


def test_kept_v1_grid_member_tracks_subsequent_edits():
    def member(prompt, version, group="G1"):
        cell = {"cell_index": 1, "resource_id": "B", "image_prompt": prompt}
        if version == 1:
            cell["transition"] = {"from_resource_id": "A", "action": "推镜"}
        return ArtifactBasis.build(
            "artifact-visual/grid-member", kind_version=version, inputs={"group_id": group, "cell": cell}
        )

    kept = member("破晓", 1)
    record = {IMAGE_ARTIFACT_BASIS_FIELD: member("雨夜", 1).to_evidence_dict(), KEPT_SHEET_BASIS_DIGEST: kept.digest}
    key = ArtifactKey.episode_storyboard(1, "B")
    path = "storyboards/scene_B.png"
    adapter = InMemoryArtifactManifestAdapter(artifacts={path})
    adapter.put_entry(key, ArtifactManifestEntry(artifact_path=path, basis_digest=kept.digest))
    for target, expected in [
        (member("破晓", 2), ArtifactStatus.CURRENT),
        (member("正午", 2), ArtifactStatus.STALE),
        (member("破晓", 2, "G2"), ArtifactStatus.STALE),
    ]:
        basis = matching_grid_basis(target, "storyboards", "B", record)
        assert ArtifactManifest(adapter).compare(key, artifact_path=path, basis=basis).status is expected
