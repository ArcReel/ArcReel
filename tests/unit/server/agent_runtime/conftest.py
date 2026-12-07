import pytest

from lib.agent import cli_lifecycle


@pytest.fixture(autouse=True)
def isolated_login_shell(monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    cli_lifecycle.get_login_shell_path(force_refresh=True)
