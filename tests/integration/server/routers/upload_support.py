import asyncio
import threading
from functools import partial

import pytest

from tests.factories import solid_image_bytes

upload_image_bytes = partial(solid_image_bytes, color=(255, 0, 0))


async def cancel_while_staging(monkeypatch, router, upload):
    started = threading.Event()
    release = threading.Event()
    staged = threading.Event()
    original_stage = router.stage_uploaded_bytes

    def stage(*args, **kwargs):
        started.set()
        assert release.wait(5)
        try:
            return original_stage(*args, **kwargs)
        finally:
            staged.set()

    monkeypatch.setattr(router, "stage_uploaded_bytes", stage)
    task = asyncio.create_task(upload)
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(staged.wait, 5)
