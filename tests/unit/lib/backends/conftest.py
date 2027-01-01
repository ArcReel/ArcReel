import platform

import pytest


@pytest.fixture(autouse=True)
def sdk_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    # SDK 填充请求头时会用 platform.platform() 启动 uname 和 file 探测宿主。
    monkeypatch.setattr(platform, "platform", lambda *args, **kwargs: platform.system())
