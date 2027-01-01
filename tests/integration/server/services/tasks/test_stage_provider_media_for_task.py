from pathlib import Path

import pytest

from tests.integration.server.services.tasks.reference_video_tasks_support import cancel_during_staging


async def test_provider_media_staging_cleanup_survives_repeated_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from lib.script.reference_video.execution_checkpoint import ProviderMediaInput
    from server.services.tasks import reference_video_tasks as rvt

    project_path = tmp_path / "demo"
    image = project_path / "characters" / "Alice.png"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"image")
    await cancel_during_staging(
        monkeypatch,
        rvt._stage_provider_media_for_task(
            project_path,
            "task-double-cancel",
            (ProviderMediaInput(image, "reference_image", "character", "Alice", "sheet"),),
        ),
        twice=True,
    )
    assert not (project_path / ".arcreel" / "tasks" / "task-double-cancel" / "provider_media").exists()
