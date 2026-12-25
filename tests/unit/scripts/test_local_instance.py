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


@pytest.mark.parametrize("flag", ["--skip-build", "--no-build"])
def test_start_reuses_dist(flag):
    assert local_instance.build_parser().parse_args(["start", flag]).skip_build is True


def test_nonempty_data_dir_preserves_evidence_and_suggests_temporary_dir(tmp_path):
    evidence = tmp_path / "note.txt"
    evidence.write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"省略 --data-dir.*空目录.*证据文件请放在数据目录之外"):
        local_instance.prepare_data_dir(tmp_path)
    assert evidence.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / local_instance.SENTINEL_NAME).exists()
