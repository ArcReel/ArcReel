import pytest

from lib.agent import cli_lifecycle


@pytest.fixture(autouse=True)
def fixed_login_shell_path(monkeypatch):
    monkeypatch.setattr(cli_lifecycle, "get_login_shell_path", lambda **_: None)
