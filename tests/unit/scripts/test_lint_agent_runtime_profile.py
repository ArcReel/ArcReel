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


def test_lint_validates_trigger_eval_files(tmp_path: Path) -> None:
    profile = tmp_path / "agent_runtime_profile"
    skill_dir = profile / ".agents" / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (profile / "AGENTS.md").write_text("# Demo\n", encoding="utf-8")
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\n# Demo\n", encoding="utf-8")

    eval_dir = tmp_path / "evals" / profile.name
    eval_dir.mkdir(parents=True)
    valid_trigger = eval_dir / "demo-skill-trigger-eval.json"
    valid_trigger.write_text(
        '[{"query":"帮我执行 demo","should_trigger":true},{"query":"只看进度","should_trigger":false}]',
        encoding="utf-8",
    )
    assert lint_profile(profile, registered_tools=set()) == []

    (eval_dir / "unknown-skill-trigger-eval.json").write_text(
        '[{"query":"hello","should_trigger":"yes"},{"query":"","should_trigger":1}]',
        encoding="utf-8",
    )
    errors = lint_profile(profile, registered_tools=set())
    assert any("unknown trigger-eval target skill 'unknown-skill'" in error for error in errors)
    assert any("should_trigger must be a bool" in error for error in errors)
    assert any("query must be a non-empty string" in error for error in errors)
    assert any("at least one true and one false query" in error for error in errors)
