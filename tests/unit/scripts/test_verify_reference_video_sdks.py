from datetime import date, datetime
from pathlib import Path

import pytest

import scripts.verify_reference_video_sdks as mod
from arcreel_market_core.video_backend_contract import (
    VideoCapabilities,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from scripts.verify_reference_video_sdks import (
    Provider,
    RunResult,
    clamp_refs_for_backend,
    parse_args,
    render_report,
    run_once,
)
from tests.fakes import write_backend_output


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--provider", "unknown"],
        ["--provider", "ark", "--refs", "0"],
        ["--provider", "ark", "--refs", "-1"],
        ["--provider", "ark", "--refs", "abc"],
        ["--provider", "ark", "--duration", "0"],
        ["--provider", "ark", "--duration", "-1"],
    ],
)
def test_parse_args_rejects_invalid_inputs(argv: list[str]):
    with pytest.raises(SystemExit):
        parse_args(argv)


def test_parse_args_defaults_and_overrides():
    for name in ("ark", "grok", "veo", "sora"):
        args = parse_args(["--provider", name])
        assert args.provider == Provider(name)
        assert args.refs == 3
        assert args.duration == 5
        assert args.multi_shot is False
        assert args.report_dir.name == "verification-reports"

    overridden = parse_args(["--provider", "grok", "--refs", "7", "--duration", "10", "--multi-shot"])
    assert overridden.provider == Provider.GROK
    assert overridden.refs == 7
    assert overridden.duration == 10
    assert overridden.multi_shot is True


def _run_result(
    provider: Provider,
    *,
    refs: int = 3,
    duration: int = 5,
    success: bool = True,
    error: str | None = None,
    note: str = "",
) -> RunResult:
    return RunResult(
        provider=provider,
        model="test-model",
        refs=refs,
        duration=duration,
        multi_shot=False,
        success=success,
        elapsed_sec=12.3 if success else 0.0,
        request_bytes=1024 if success else 0,
        error=error,
        video_path=None,
        note=note,
    )


def test_render_report_handles_rows_and_empty_results():
    results = [
        _run_result(Provider.ARK, refs=9, duration=10, note="fast mode"),
        _run_result(Provider.SORA, success=False, error="422 Unprocessable"),
    ]
    md = render_report(results, generated_at=datetime(2026, 4, 20, 12, 0))
    assert "# Reference-to-Video SDK 验证报告" in md
    assert "2026-04-20" in md
    assert "| Provider | Model | Refs | Duration | Multi-shot | Result | Elapsed | Bytes | Note |" in md
    assert "| ark |" in md
    assert "| sora |" in md
    assert "FAIL" in md
    assert "422 Unprocessable" in md

    empty = render_report([], generated_at=datetime(2026, 4, 20, 12, 0))
    assert "# Reference-to-Video SDK 验证报告" in empty
    assert "_no results_" in empty


class _FakeBackend:
    name = "fake"
    model = "fake-v1"
    video_capabilities = VideoCapabilities(max_reference_images=9)

    def __init__(self, *, max_refs: int = 9, write_output: bool = True, error: str | None = None) -> None:
        self.video_capabilities = VideoCapabilities(max_reference_images=max_refs)
        self.write_output = write_output
        self.error = error
        self.calls: list[VideoGenerationRequest] = []

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        self.calls.append(request)
        if self.error:
            raise RuntimeError(self.error)
        if self.write_output:
            await write_backend_output(request.output_path, b"\x00fake-video-payload")
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=self.name,
            model=self.model,
            duration_seconds=request.duration_seconds,
        )


@pytest.mark.asyncio
async def test_run_once_success_multi_shot_and_failure_modes(tmp_path: Path):
    backend = _FakeBackend()
    result = await run_once(
        provider=Provider.ARK, backend=backend, refs=3, duration=5, multi_shot=True, work_dir=tmp_path / "ok"
    )
    assert result.success is True
    assert result.refs == 3
    assert result.duration == 5
    assert result.error is None
    req = backend.calls[-1]
    assert req.reference_images is not None
    assert len(req.reference_images) == 3
    assert "Shot 1" in req.prompt
    assert "Shot 2" in req.prompt

    no_write = await run_once(
        provider=Provider.ARK,
        backend=_FakeBackend(write_output=False),
        refs=2,
        duration=5,
        multi_shot=False,
        work_dir=tmp_path / "no_write",
    )
    assert no_write.success is False
    assert "missing or empty" in (no_write.error or "")

    failed = await run_once(
        provider=Provider.ARK,
        backend=_FakeBackend(error="boom: payload too large"),
        refs=3,
        duration=5,
        multi_shot=False,
        work_dir=tmp_path / "fail",
    )
    assert failed.success is False
    assert "payload too large" in (failed.error or "")


def test_clamp_refs_for_backend():
    clamped, note = clamp_refs_for_backend(requested=7, caps=VideoCapabilities(max_reference_images=3))
    assert clamped == 3
    assert "clamped" in note.lower()

    passthrough, empty_note = clamp_refs_for_backend(requested=3, caps=VideoCapabilities(max_reference_images=9))
    assert passthrough == 3
    assert empty_note == ""

    with pytest.raises(ValueError, match="does not support reference_images"):
        clamp_refs_for_backend(requested=1, caps=VideoCapabilities(max_reference_images=0))


def test_resolve_backend_delegates_to_create_backend(monkeypatch):
    called: list[str] = []
    fake = _FakeBackend()
    monkeypatch.setattr(mod, "create_backend", lambda name: called.append(name) or fake)

    assert mod.resolve_backend(Provider.VEO) is fake
    assert called == [mod.PROVIDER_GEMINI]


@pytest.mark.asyncio
async def test_run_with_backend_writes_clamps_fails_and_preserves_existing_rows(tmp_path: Path, monkeypatch):
    class _FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return date(2026, 6, 15)

    monkeypatch.setattr(mod, "date", _FixedDate)
    report_dir = tmp_path / "reports"
    work_dir = tmp_path / "work"
    report_dir.mkdir(parents=True)
    report_path = report_dir / "reference-video-sdks-2026-06-15.md"
    report_path.write_text(
        "\n".join(
            [
                "# Title",
                "",
                "| Provider | Model | Refs | Duration | Multi-shot | Result | Elapsed | Bytes | Note |",
                "|---|---|---|---|---|---|---|---|---|",
                "| grok | m1 | 3 | 5s | no | FAIL: Provider timeout after 30s | 30.0s | 0 |  |",
                "| veo | m2 | 3 | 5s | no | PASS | 1.0s | 0 | --- legacy --- |",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(mod, "resolve_backend", lambda p: _FakeBackend(max_refs=2))
    code = await mod.run_with_backend(
        provider=mod.Provider.ARK,
        refs=5,
        duration=5,
        multi_shot=True,
        report_dir=report_dir,
        work_dir=work_dir,
    )
    assert code == 0
    content = report_path.read_text(encoding="utf-8")
    assert "| ark |" in content
    assert "PASS" in content
    assert "clamped" in content
    assert "Provider timeout after 30s" in content
    assert "--- legacy ---" in content

    monkeypatch.setattr(mod, "resolve_backend", lambda p: _FakeBackend(error="boom"))
    fail_code = await mod.run_with_backend(
        provider=mod.Provider.SORA,
        refs=3,
        duration=5,
        multi_shot=False,
        report_dir=report_dir,
        work_dir=work_dir,
    )
    assert fail_code == 2
    after_fail = report_path.read_text(encoding="utf-8")
    assert "| sora |" in after_fail
    assert "FAIL" in after_fail
    assert "| ark |" in after_fail
