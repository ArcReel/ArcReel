import pytest

from lib.agent import cli_lifecycle


@pytest.fixture(autouse=True)
def isolated_login_shell(monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    cli_lifecycle.get_login_shell_path(force_refresh=True)


@pytest.fixture(autouse=True)
def skip_bundled_ffmpeg_probe(monkeypatch):
    # 真实可执行文件的安装与 PATH 回退由集成层的 test_cli_managed_paths 覆盖。
    monkeypatch.setattr("server.agent_runtime.process_env.ensure_agent_ffmpeg", lambda _dir: None)
