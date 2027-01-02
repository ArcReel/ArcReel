import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import generate_style_thumbnails as thumbnails
from scripts import verify_reference_video_sdks as sdk


def test_failed_style_generation_preserves_existing_thumbnail(tmp_path):
    output = tmp_path / "live_kdrama.png"
    output.write_bytes(b"old image")

    def fail_after_write(request):
        request.output_path.write_bytes(b"partial")
        raise OSError("interrupted")

    backend = Mock(generate=AsyncMock(side_effect=fail_after_write))
    _, ok, error = asyncio.run(thumbnails.generate_one(backend, asyncio.Semaphore(1), output.stem, output))
    assert not ok
    assert "interrupted" in error
    assert output.read_bytes() == b"old image"


def test_sdk_report_preserves_multiline_failure_and_respects_clamped_refs(tmp_path, monkeypatch):
    backend = Mock(model="mock", generate=AsyncMock(side_effect=RuntimeError("a|b\r\ndetail")))
    backend.video_capabilities.max_reference_images = 1
    monkeypatch.setattr(sdk, "resolve_backend", lambda provider: backend)
    code = asyncio.run(
        sdk.run_with_backend(
            provider=sdk.Provider.ARK, refs=3, duration=5, multi_shot=True, work_dir=tmp_path, report_dir=tmp_path
        )
    )
    assert code == 2
    request = backend.generate.call_args.args[0]
    assert len(request.reference_images) == 1
    prompt = request.prompt
    assert "[图2]" not in prompt
    assert "(2s)" in prompt
    assert "(3s)" in prompt
    (report,) = tmp_path.glob("*.md")
    assert "a&#124;b<br>detail" in report.read_text(encoding="utf-8")


def test_empty_stack_sample_reports_zero_busy_threads():
    from scripts.perf.harness import StackSampler

    assert StackSampler(0.01).summary()["busy_samples"] == 0


def test_perf_rejects_zero_repetitions_before_creating_data(tmp_path, monkeypatch, capsys):
    from scripts.perf import bench

    monkeypatch.setattr(sys, "argv", ["bench", "idle", "--reps", "0", "--data-root", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        bench.main()
    assert exc.value.code == 2
    assert "--reps" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())
