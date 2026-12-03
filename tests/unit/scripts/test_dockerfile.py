"""Regression checks for production Dockerfile dependency and startup settings."""

from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.unit
def test_dockerfile_does_not_sync_dev_deps_or_run_uv_sync_at_startup() -> None:
    """Production image must freeze non-dev deps at build time and start uvicorn directly."""
    content = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert 'PATH="/app/.venv/bin:$PATH"' in content
    assert "uv sync --frozen --no-dev --no-install-project" in content
    assert "uv sync --frozen --no-dev\n" in content

    cmd_lines = [line.strip() for line in content.splitlines() if line.startswith("CMD ")]
    assert cmd_lines == [
        'CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "1241", "--timeout-graceful-shutdown", "10"]'
    ]
    assert all("uv run" not in line for line in cmd_lines)
