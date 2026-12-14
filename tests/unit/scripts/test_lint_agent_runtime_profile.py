"""确保 Agent Runtime Profile 静态完整性检查在本地单测与 CI 中保持一致。"""

from pathlib import Path

from scripts.lint_agent_runtime_profile import lint_profile

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_agent_runtime_profile_integrity() -> None:
    assert lint_profile(_REPO_ROOT / "agent_runtime_profile") == []
