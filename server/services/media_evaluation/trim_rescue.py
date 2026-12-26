from lib.video_review.signals import VideoSignals


def recommended_out(signals: VideoSignals, decay_start_sec: float, *, has_dialogue: bool) -> float | None:
    out = round(decay_start_sec, 2)
    if not 1 <= out < signals.duration_seconds:
        return None
    end = signals.last_speech_end_seconds
    if has_dialogue and (end is None or end + 0.25 > out):
        return None
    return out
