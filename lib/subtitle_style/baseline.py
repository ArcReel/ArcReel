"""剪映草稿、成片烧入和剪辑预览共用的字幕样式基线。"""

from dataclasses import dataclass

JIANYING_FONT_PX_PER_SIZE_AT_1080_WIDTH = 6.2
"""剪映专业版 6.x 在画布宽 1080 时，``TextStyle.size = 1`` 的全角字宽约为 6.2 像素，
并随画布宽度等比缩放（约 ``size * 6.2 * width / 1080`` 像素）。
"""


@dataclass(frozen=True, slots=True)
class SubtitleStyleBaseline:
    """``size`` 是剪映字号，``em_at_1080_short_side`` 是短边 1080 时的目标字身（像素），
    ``max_line_width`` 是行宽占画布宽度的比例。``transform_y`` 与 ``extra_track_raise`` 均以
    半个画布高为单位，其中 ``transform_y`` 取 −1 为底边、0 为居中。
    """

    size: float
    em_at_1080_short_side: int
    max_line_width: float
    transform_y: float
    extra_track_raise: float


def subtitle_style_baseline(width: int, height: int) -> SubtitleStyleBaseline:
    if width <= 0 or height <= 0:
        width, height = 9, 16
    portrait = height > width
    target_em = 60 if portrait else 40
    return SubtitleStyleBaseline(
        size=round((target_em / JIANYING_FONT_PX_PER_SIZE_AT_1080_WIDTH) * (min(width, height) / width), 1),
        em_at_1080_short_side=target_em,
        max_line_width=0.82 if portrait else 0.6,
        transform_y=-0.75 if portrait else -0.8,
        extra_track_raise=0.2 if portrait else 0.24,
    )


__all__ = ["JIANYING_FONT_PX_PER_SIZE_AT_1080_WIDTH", "SubtitleStyleBaseline", "subtitle_style_baseline"]
