from pathlib import Path

import httpx2

from arcreel_market_core.video_backend_contract import VideoGenerationRequest


def json_response(body: dict, status_code: int = 200) -> httpx2.Response:
    return httpx2.Response(status_code, json=body)


def video_request(tmp_path: Path, **overrides) -> VideoGenerationRequest:
    params: dict = {
        "prompt": "p",
        "output_path": tmp_path / "o.mp4",
        "aspect_ratio": "9:16",
        "duration_seconds": 5,
    }
    params.update(overrides)
    return VideoGenerationRequest(**params)


def write_image(path: Path, payload: bytes) -> Path:
    path.write_bytes(payload)
    return path
