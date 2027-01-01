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


@pytest.mark.parametrize(
    "kwargs", [{"port": 65536}, {"port": -1}, {"wait_timeout": float("nan")}, {"wait_timeout": float("inf")}]
)
def test_bad_start_args_are_rejected_before_build(tmp_path, kwargs):
    def unexpected_build(*args, **options):
        pytest.fail("invalid arguments must not trigger a build")

    with pytest.raises(ValueError, match=r"端口|等待超时"):
        local_instance.start_instance(root=tmp_path, runner=unexpected_build, **kwargs)


def test_doctor_rejects_malformed_state_as_json(tmp_path, capsys):
    import json
    import runpy

    doctor = runpy.run_path(str(local_instance.ROOT / ".agents/skills/verify-arcreel/scripts/doctor.py"))
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    assert doctor["main"](["--state-file", str(state)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert "格式无效" in result["error"]


def test_doctor_checks_vite_glob_and_auth_response(tmp_path, monkeypatch):
    import os
    import runpy

    doctor = runpy.run_path(str(local_instance.ROOT / ".agents/skills/verify-arcreel/scripts/doctor.py"))
    index = tmp_path / "frontend/dist/index.html"
    index.parent.mkdir(parents=True)
    index.touch()
    os.utime(index, (1, 1))
    assert doctor["check_dist_fresh"](tmp_path)["ok"] is True
    (tmp_path / "frontend/vite.config.js").touch()
    assert doctor["check_dist_fresh"](tmp_path)["ok"] is False
    check = doctor["check_auth_status"]
    for body, expected, ok in [
        ('{"enabled":false}', False, True),
        ("{}", False, False),
        ('{"enabled":"false"}', True, False),
        ("[]", False, False),
    ]:
        monkeypatch.setitem(check.__globals__, "http_get", lambda url, body=body: (200, "", body, None))
        assert check("http://localhost", expected)["ok"] is ok
