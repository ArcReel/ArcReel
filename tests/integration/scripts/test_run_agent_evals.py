import asyncio
import json
import sys

from scripts import run_agent_evals as ev


def test_agent_timeout_preserves_completed_instance_command(tmp_path, monkeypatch):
    event = {
        "type": "item.completed",
        "item": {
            "type": "command_execution",
            "command": "python scripts/local_instance.py start",
            "exit_code": 0,
            "aggregated_output": '{"data_dir":"/demo"}',
        },
    }
    create = asyncio.create_subprocess_exec

    async def run_stub(*cmd, **kwargs):
        code = f"import time; print({json.dumps(event)!r}, flush=True); time.sleep(20)"
        return await create(sys.executable, "-c", code, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", run_stub)
    trace = asyncio.run(ev._run_codex_agent(cwd=tmp_path, prompt="", timeout_s=1))
    assert trace.returncode == 124
    assert trace.shell_commands[0]["output"] == '{"data_dir":"/demo"}'
