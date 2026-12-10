import pytest

from lib.artifacts.artifact_provenance import (
    build_script_plan_basis,
    decode_script_plan_source,
)


def test_script_plan_basis_tracks_rendered_asset_order_but_ignores_unrendered_fields() -> None:
    project = {
        "content_mode": "drama",
        "generation_mode": "storyboard",
        "overview": {},
        "style": "写实",
        "style_description": "自然光",
        "characters": {
            "阿黎": {"description": "蓝衣", "character_sheet": "characters/old.png"},
            "小满": {"description": "红衣"},
        },
        "scenes": {},
        "props": {},
        "episodes": [],
    }

    baseline = build_script_plan_basis("同一份原文", episode=1, project=project)
    unrendered_changes = build_script_plan_basis(
        "同一份原文",
        episode=1,
        project={
            **project,
            "style_description": "高反差",
            "characters": {
                "阿黎": {"description": "金衣", "character_sheet": "characters/new.png"},
                "小满": {"description": "绿衣"},
            },
        },
    )
    reordered = build_script_plan_basis(
        "同一份原文",
        episode=1,
        project={
            **project,
            "characters": {
                "小满": {"description": "红衣"},
                "阿黎": {"description": "蓝衣"},
            },
        },
    )

    assert unrendered_changes.digest == baseline.digest
    assert reordered.digest != baseline.digest


def test_reference_script_plan_basis_preserves_rendered_outline_whitespace() -> None:
    project = {
        "content_mode": "drama",
        "generation_mode": "reference_video",
        "overview": {},
        "characters": {},
        "scenes": {},
        "props": {},
        "episodes": [{"episode": 1, "outline": {"story_beats": [" 旧节点 "]}}],
    }

    baseline = build_script_plan_basis("同一份原文", episode=1, project=project)
    trimmed = build_script_plan_basis(
        "同一份原文",
        episode=1,
        project={
            **project,
            "episodes": [{"episode": 1, "outline": {"story_beats": ["旧节点"]}}],
        },
    )

    assert trimmed.digest != baseline.digest


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"line one\r\nline two\r\n", "line one\nline two\n"),
        (b"line one\rline two", "line one\nline two"),
        (b"line one\nline two\n", "line one\nline two\n"),
    ],
)
def test_decode_script_plan_source_matches_universal_newline_reads(raw: bytes, expected: str) -> None:
    """Basis reconstruction decodes the source exactly as ``Path.read_text`` hands it to the tools."""
    assert decode_script_plan_source(raw) == expected


def test_script_plan_basis_is_stable_across_source_line_endings() -> None:
    """A source persisted with CRLF yields the same basis as the LF text the split tool froze."""
    project = {"content_mode": "narration", "generation_mode": "storyboard", "episodes": [{"episode": 1}]}
    frozen = build_script_plan_basis("第一行\n第二行\n", episode=1, project=project)
    reconstructed = build_script_plan_basis(
        decode_script_plan_source("第一行\r\n第二行\r\n".encode()),
        episode=1,
        project=project,
    )
    assert reconstructed.digest == frozen.digest
