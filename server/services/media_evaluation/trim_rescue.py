import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from lib.video_review.signals import VideoSignals


@dataclass(frozen=True)
class EvaluationThresholds:
    high: float = 0.80
    opening: float = 0.65
    clean: float = 0.25


THRESHOLDS = EvaluationThresholds()


def windows(duration: float) -> list[tuple[float, float]]:
    if not 2 <= duration <= 60:
        return []
    start = duration - 5 if duration > 10 else 0.0
    count = math.floor(duration - start + 0.5)
    return [(start + i, start + i + 1 if i + 1 < count else duration) for i in range(count)]


def isolated_cut(signals: VideoSignals) -> float | None:
    duration = signals.duration_seconds
    cuts = [c for c in signals.cuts if max(1, duration / 2) <= c < duration]
    return cuts[0] if len(cuts) == 1 else None


def recommended_out(signals: VideoSignals, pts: Sequence[float], probabilities: Mapping[str, float]) -> float | None:
    duration = signals.duration_seconds
    spans = windows(duration)
    t = THRESHOLDS
    if (
        not spans
        or len(pts) < 2
        or signals.audio_state == "unknown"
        or probabilities["opening_body_intact"] < t.opening
        or probabilities["tail_only_decay"] < t.high
    ):
        return None
    broken = [probabilities[f"broken_{i:02}"] for i in range(len(spans))]
    k = len(spans)
    while k and broken[k - 1] >= t.high:
        k -= 1
    if k == 0 or k == len(spans):
        return None
    if k >= 2 and t.clean < broken[k - 1] < t.high:
        k -= 1
    if any(p > t.clean for p in broken[:k]):
        return None

    a, b = spans[k]
    frame_duration = pts[-1] - pts[-2]
    anchors = {
        span.start
        for span in (*signals.black, *signals.freeze)
        if max(1, a - 0.15) <= span.start < b and span.end >= duration - frame_duration
    }
    cut = isolated_cut(signals)
    if cut is not None and a <= cut < b and probabilities.get("before_cut_intact", 0) >= t.high:
        anchors.add(cut)
    if len(anchors) > 1 or (not anchors and len(spans) - k < 2):
        return None
    target = next(iter(anchors), a)
    out = math.floor(1000 * max((p for p in pts if p <= target - 1e-4), default=0.0)) / 1000
    if out < max(1.0, duration / 2 - frame_duration) or duration - out < 0.25:
        return None
    end = signals.last_sound_end_seconds
    if signals.audio_state == "sound" and (end is None or end + 0.25 > out):
        return None
    return out
