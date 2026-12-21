import io
import sys
from pathlib import Path

import pytest

from scripts import local_instance


def test_isolated_processes_use_utf8_even_with_legacy_parent_encoding() -> None:
    parent = {"PYTHONUTF8": "0", "PYTHONIOENCODING": "gbk", "DATABASE_URL": "private"}
    for env in (local_instance.tool_env(parent), local_instance.build_backend_env(Path("项目"), base_env=parent)):
        assert env["PYTHONUTF8"] == "1"
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert "DATABASE_URL" not in env
    assert local_instance.build_backend_env(Path("项目"), base_env=parent)["ARCREEL_OFFICIAL_SERVICE_URL"] == ""
    mock_env = {**parent, "ARCREEL_OFFICIAL_SERVICE_URL": "http://127.0.0.1:18999"}
    assert (
        local_instance.build_backend_env(Path("项目"), base_env=mock_env)["ARCREEL_OFFICIAL_SERVICE_URL"]
        == "http://127.0.0.1:18999"
    )


def test_status_writes_utf8_to_legacy_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    output = io.BytesIO()
    out = io.TextIOWrapper(output, encoding="gbk", write_through=True)
    err = io.TextIOWrapper(io.BytesIO(), encoding="gbk", write_through=True)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(local_instance, "instance_status", lambda **kwargs: {"healthy": True, "path": "项目"})
    assert local_instance.main(["status", "--data-dir", "项目"]) == 0
    assert "项目" in output.getvalue().decode("utf-8")
    assert err.encoding == "utf-8"
