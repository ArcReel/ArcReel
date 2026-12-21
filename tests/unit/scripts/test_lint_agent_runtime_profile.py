"""确保 Agent Runtime Profile 静态完整性检查在本地单测与 CI 中保持一致。"""

from pathlib import Path

from scripts.lint_agent_runtime_profile import lint_profile

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_agent_runtime_profile_integrity() -> None:
    assert lint_profile(_REPO_ROOT / "agent_runtime_profile") == []


def test_lint_checks_evals_outside_the_installed_profile(tmp_path: Path) -> None:
    profile = tmp_path / "agent_runtime_profile"
    profile.mkdir()
    (profile / "AGENTS.md").write_text("Agent")
    suite = tmp_path / "evals" / profile.name / "evals"
    suite.mkdir(parents=True)
    (suite / "evals.json").write_text(
        '{"evals":[{"id":1,"target_skills":["retired"],"expected_output":"mcp__arcreel__retired_tool"}]}'
    )
    errors = lint_profile(profile, registered_tools=set())
    assert any("unknown target skill 'retired'" in error for error in errors)
    assert any("unregistered MCP tool mcp__arcreel__retired_tool" in error for error in errors)
