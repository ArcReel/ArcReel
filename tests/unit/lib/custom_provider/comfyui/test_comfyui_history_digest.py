"""``history_digest`` 对 ``execution_error`` 中巨型 ``current_inputs``/``current_outputs`` 的瘦身测试。"""

import copy
import json

from lib.custom_provider.comfyui.artifacts import history_digest, terminal_failure
from lib.custom_provider.comfyui.failures import EXECUTION_ERROR


def test_history_digest_strips_huge_execution_error_payload_without_mutating_entry() -> None:
    huge_tensor = "x" * 3_500_000
    entry = {
        "status": {
            "status_str": "error",
            "completed": False,
            "messages": [
                ["execution_start", {"prompt_id": "p-1", "timestamp": 1}],
                [
                    "execution_error",
                    {
                        "prompt_id": "p-1",
                        "node_id": "5",
                        "node_type": "CustomVideoRender",
                        "exception_type": "RuntimeError",
                        "exception_message": "HTTP 400: bad option " + ("A" * 5000),
                        "traceback": [f"line-{i}-" + ("t" * 800) for i in range(30)],
                        "executed": [f"n{i}" for i in range(100)],
                        "timestamp": 2,
                        "current_inputs": {"images": [huge_tensor]},
                        "current_outputs": {"latent": [huge_tensor]},
                    },
                ],
            ],
        },
        "outputs": {
            "7": {"videos": [{"filename": "ok.mp4"}]},
            "99": {"blob": huge_tensor},
        },
    }
    snapshot = copy.deepcopy(entry)

    digest = history_digest(entry, ("7",))
    encoded = json.dumps(digest)

    # 原始入参不得被原地改动
    assert entry == snapshot

    # 摘要体积远小于 8 KB，且彻底剥离 current_inputs / current_outputs
    assert len(encoded) < 8192
    err_event, err_data = digest["status"]["messages"][1]
    assert err_event == "execution_error"
    assert "current_inputs" not in err_data
    assert "current_outputs" not in err_data
    assert len(err_data["exception_message"]) == 2048
    assert len(err_data["traceback"]) == 8
    assert all(len(line) == 500 for line in err_data["traceback"])
    assert err_data["traceback"][-1].startswith("line-29-")
    assert len(err_data["executed"]) == 64

    # 非错误事件与目标输出节点完整保留
    assert digest["status"]["messages"][0] == ["execution_start", {"prompt_id": "p-1", "timestamp": 1}]
    assert digest["outputs"] == {"7": {"videos": [{"filename": "ok.mp4"}]}}

    # terminal_failure 在瘦身后仍能准确识别错误类型、节点名与异常摘要
    failure = terminal_failure(digest)
    assert failure is not None
    assert failure.code == EXECUTION_ERROR
    assert failure.node_type == "CustomVideoRender"
    assert failure.exception_type == "RuntimeError"
    assert failure.params["node"] == "CustomVideoRender"
    assert "RuntimeError: HTTP 400: bad option" in failure.params["detail"]


def test_history_digest_redacts_credentials_before_clipping_error_text() -> None:
    def quoted_password(limit: int) -> str:
        return 'failed with password="private-value'.rjust(limit) + '"'

    error = {
        "exception_message": quoted_password(2048),
        "traceback": [quoted_password(500), {"step": "upload", "password": ["private-value"]}],
    }
    entry = {"status": {"messages": [["execution_error", error]]}}

    digest = history_digest(entry, ())

    payload = digest["status"]["messages"][0][1]
    assert "failed with" in payload["exception_message"]
    assert "failed with" in payload["traceback"][0]
    assert "upload" in payload["traceback"][1]
    assert "private-value" not in json.dumps(digest)


def test_terminal_failure_keeps_node_id_for_display_only_and_redacts_nested_values() -> None:
    error = {
        "node_id": "5",
        "exception_message": {"reason": "model unavailable", "token": ["private-value"]},
    }
    failure = terminal_failure({"status": {"messages": [["execution_error", error]]}})

    assert failure is not None
    assert "model unavailable" in failure.params["detail"]
    assert "private-value" not in failure.params["detail"]
    assert failure.params["node"] == "5"
    assert failure.node_type is None
    assert failure.exception_type is None
