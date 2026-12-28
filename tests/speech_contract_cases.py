"""Shared six-route speech contract cases for planning and generation entry tests."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SpeechContractCase:
    content_mode: str
    generation_mode: str
    kind: str
    unit_id: str
    mixed_unit: dict[str, Any]
    expected_locations: tuple[tuple[str | int, ...], ...]
    expected_lines: tuple[int | None, ...]

    @property
    def route_id(self) -> str:
        return f"{self.content_mode}-{self.generation_mode}"

    def unit(self) -> dict[str, Any]:
        return deepcopy(self.mixed_unit)

    def script(self) -> dict[str, Any]:
        return {"content_mode": self.content_mode, "episode": 1, self.kind: [self.unit()]}


SPEECH_CONTRACT_CASES = (
    SpeechContractCase(
        "narration",
        "storyboard",
        "segments",
        "E1S01",
        {
            "segment_id": "E1S01",
            "duration_seconds": 4,
            "novel_text": "风吹过旷野。",
            "video_prompt": '转身 <say who="阿离">快走。</say>',
        },
        (("video_prompt",), ("novel_text",)),
        (0, None),
    ),
    SpeechContractCase(
        "drama",
        "storyboard",
        "scenes",
        "E1S01",
        {
            "scene_id": "E1S01",
            "duration_seconds": 4,
            "video_prompt": '转身 <say who="阿离">快走。</say>',
            "voiceover": "风吹过旷野。",
        },
        (("video_prompt",), ("voiceover",)),
        (0, None),
    ),
    SpeechContractCase(
        "ad",
        "storyboard",
        "shots",
        "E1S01",
        {
            "shot_id": "E1S01",
            "duration_seconds": 4,
            "voiceover_text": "风吹过旷野。",
            "video_prompt": '转身 <say who="阿离">快走。</say>',
        },
        (("video_prompt",), ("voiceover_text",)),
        (0, None),
    ),
    *(
        SpeechContractCase(
            content_mode,
            "reference_video",
            "video_units",
            "E1U1",
            {
                "unit_id": "E1U1",
                "duration_seconds": 4,
                "text": '旷野长风 <say who="阿离">快走。</say>',
                "voiceover": "风吹过旷野。",
            },
            (("text",), ("voiceover",)),
            (0, None),
        )
        for content_mode in ("narration", "drama", "ad")
    ),
)
