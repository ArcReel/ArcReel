"""Tests for AssistantService.list_available_skills with agent_runtime_profile."""

import logging
from pathlib import Path
from unittest.mock import patch

import pytest

from lib.project.project_manager import ProjectManager
from server.agent_runtime.service import AssistantService


def _make_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_root: Path) -> AssistantService:
    monkeypatch.setenv("ARCREEL_PROFILE_DIR", str(profile_root))
    with patch.object(AssistantService, "__init__", lambda self, *a, **kw: None):
        service = AssistantService.__new__(AssistantService)
        service.project_root = tmp_path
        service.pm = ProjectManager(tmp_path / "projects")
    return service


class TestListAvailableSkills:
    def test_lists_skills_from_agent_runtime_profile(self, tmp_path, monkeypatch):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "test-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: test-skill\ndescription: A test skill\n---\n", encoding="utf-8")

        dev_skill = tmp_path / ".claude" / "skills" / "dev-tool"
        dev_skill.mkdir(parents=True)
        (dev_skill / "SKILL.md").write_text("---\nname: dev-tool\ndescription: Dev only\n---\n", encoding="utf-8")

        names = [s["name"] for s in _make_service(tmp_path, monkeypatch, profile_root).list_available_skills()]
        assert "test-skill" in names
        assert "dev-tool" not in names

    def test_returns_empty_when_no_profile(self, tmp_path, monkeypatch):
        assert _make_service(tmp_path, monkeypatch, tmp_path / "missing-profile").list_available_skills() == []

    def test_lists_skill_with_only_content_mode_variants(self, tmp_path, monkeypatch):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "video-workflow"
        skill_dir.mkdir(parents=True)
        for mode in ("narration", "drama", "ad"):
            (skill_dir / f"SKILL.{mode}.md").write_text(
                f"---\nname: video-workflow\ndescription: {mode} variant\n---\n", encoding="utf-8"
            )

        names = [s["name"] for s in _make_service(tmp_path, monkeypatch, profile_root).list_available_skills()]
        assert "video-workflow" in names

    @pytest.mark.parametrize("include_common", [False, True])
    def test_skips_incomplete_or_conflicting_variants(self, tmp_path, monkeypatch, caplog, include_common):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "broken-variants"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.narration.md").write_text(
            "---\nname: broken-variants\ndescription: Narration\n---\n", encoding="utf-8"
        )
        if include_common:
            (skill_dir / "SKILL.md").write_text(
                "---\nname: broken-variants\ndescription: Common\n---\n", encoding="utf-8"
            )

        service = _make_service(tmp_path, monkeypatch, profile_root)
        with caplog.at_level(logging.WARNING, logger="server.agent_runtime.service"):
            assert service.list_available_skills() == []
        assert "跳过" in caplog.text

    @pytest.mark.parametrize(
        ("valid_bytes", "invalid_text"),
        [
            (
                b"---\r\nname: valid\r\ndescription: Valid on Windows\r\n---\r\nBody\r\n",
                "---\nname: invalid\ndescription: Invalid delimiter\n---oops\nBody\n",
            ),
            (
                b"\xef\xbb\xbf---\nname: valid\ndescription: Valid with BOM\n---\nBody\n",
                "\n---\nname: invalid\ndescription: Shifted delimiter\n---\nBody\n",
            ),
        ],
        ids=["crlf-and-bad-closing", "bom-and-shifted-opening"],
    )
    def test_frontmatter_delimiter_handling(self, tmp_path, monkeypatch, caplog, valid_bytes, invalid_text):
        profile_root = tmp_path / "agent_runtime_profile"
        skills_root = profile_root / ".agents" / "skills"
        (skills_root / "valid").mkdir(parents=True)
        (skills_root / "invalid").mkdir(parents=True)
        (skills_root / "valid" / "SKILL.md").write_bytes(valid_bytes)
        (skills_root / "invalid" / "SKILL.md").write_text(invalid_text, encoding="utf-8")

        service = _make_service(tmp_path, monkeypatch, profile_root)
        with caplog.at_level(logging.WARNING, logger="server.agent_runtime.service"):
            skills = service.list_available_skills()

        assert [skill["name"] for skill in skills] == ["valid"]
        assert "invalid skill frontmatter" in caplog.text

    def test_skips_variant_skill_when_user_invocable_disagrees(self, tmp_path, monkeypatch, caplog):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "drifted-skill"
        skill_dir.mkdir(parents=True)
        for mode, invocable in (("narration", "true"), ("drama", "false"), ("ad", "true")):
            (skill_dir / f"SKILL.{mode}.md").write_text(
                f"---\nname: drifted-skill\ndescription: {mode}\nuser-invocable: {invocable}\n---\n",
                encoding="utf-8",
            )

        service = _make_service(tmp_path, monkeypatch, profile_root)
        with caplog.at_level(logging.WARNING, logger="server.agent_runtime.service"):
            skills = service.list_available_skills()

        assert all(s["name"] != "drifted-skill" for s in skills)
        assert any("user-invocable" in record.message for record in caplog.records)

    def test_parses_quoted_colon_and_multiline_yaml_metadata(self, tmp_path, monkeypatch):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "yaml-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            '---\nname: "yaml: skill"\ndescription: >-\n  Read quoted values: safely\n'
            "  across multiple lines.\nuser-invocable: true\n---\n# Body\n",
            encoding="utf-8",
        )

        assert _make_service(tmp_path, monkeypatch, profile_root).list_available_skills() == [
            {
                "name": "yaml: skill",
                "description": "Read quoted values: safely across multiple lines.",
                "scope": "agent",
                "path": str(skill_dir / "SKILL.md"),
            }
        ]

    @pytest.mark.parametrize(
        "frontmatter",
        [
            "- not\n- an object",
            "name: ''\ndescription: valid",
            "name: valid\ndescription: ''",
            "name: valid\ndescription: valid\nuser-invocable: nope",
            "name: [broken\ndescription: invalid yaml",
        ],
    )
    def test_invalid_yaml_metadata_is_warned_and_hidden(self, tmp_path, monkeypatch, caplog, frontmatter):
        profile_root = tmp_path / "agent_runtime_profile"
        skill_dir = profile_root / ".agents" / "skills" / "broken"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\n{frontmatter}\n---\nBody must not become a fallback description.\n", encoding="utf-8"
        )

        service = _make_service(tmp_path, monkeypatch, profile_root)
        with caplog.at_level(logging.WARNING, logger="server.agent_runtime.service"):
            assert service.list_available_skills() == []
        assert "frontmatter" in caplog.text
