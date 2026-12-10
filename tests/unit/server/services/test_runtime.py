"""Shared service runtime contracts: script filename validation, migration-safe batch reads,
cancellation-shielded sync transactions, and host-independence checks.
"""

import asyncio
import threading

import pytest

from lib.infra.async_thread import run_sync_transaction


async def test_sync_transaction_finishes_worker_before_propagating_cancellation() -> None:
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def transaction() -> None:
        started.set()
        release.wait()
        finished.set()

    task = asyncio.create_task(run_sync_transaction(transaction))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
        task_results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)

    assert isinstance(task_results[0], asyncio.CancelledError)
    assert finished.is_set()


def test_unexpected_problem_hides_raw_exception_and_logs_sanitized_diagnostic(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from server.services.runtime import unexpected_problem

    secret_url = "https://bucket.example.com/key.png?X-Amz-Signature=deadbeef123456&X-Amz-Credential=AKIASECRET"
    with caplog.at_level(logging.WARNING, logger="server.services.runtime"):
        problem = unexpected_problem("rename_asset", RuntimeError(f"/Users/host/secret failed {secret_url}"))

    assert problem.code == "internal_error"
    assert "/Users/host/secret" not in problem.detail
    assert "deadbeef123456" not in problem.detail
    assert "AKIASECRET" not in problem.detail
    assert any("unexpected tool error in rename_asset" in rec.message for rec in caplog.records)
    assert all("deadbeef123456" not in rec.message for rec in caplog.records)
