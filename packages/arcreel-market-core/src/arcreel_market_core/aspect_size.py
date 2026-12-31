"""统一「比例优先、清晰度其次」的尺寸计算。

媒体生成的输出比例只有一个来源——项目的 ``aspect_ratio``，永远优先；分辨率
（预设档位或自定义值）只决定清晰度规模，**不决定比例**。本模块把这条原则收口成
纯函数与档位短边表，供各「用像素尺寸」的后端复用：

- :func:`aspect_size` —— 给定比例 + 短边目标，算出精确遵循比例、且被 ``round_to``
  整除的 ``(宽, 高)``。合法尺寸取 ``(aw·round_to, ah·round_to)`` 的整数倍，故比例
  零偏差、长宽天然整除（gpt-image-2 要求宽高均被 16 整除即由此满足）。
- :func:`resolution_to_short_edge` —— 把分辨率（``None`` / 档位词 / ``宽*高``
  自定义值 / 纯数字）规范化成「短边像素」，自定义值剥离其自带比例（取 ``min``）。

档位短边表跨后端统一（见 ``IMAGE_TIER_SHORT_EDGE`` / ``VIDEO_TIER_SHORT_EDGE``），
各后端再按自身像素约束用 ``max_long_edge`` / ``max_total_pixels`` 夹取。
"""

import logging
import math
import re

logger = logging.getLogger(__name__)

DEFAULT_SHORT_EDGE = 720

IMAGE_TIER_SHORT_EDGE: dict[str, int] = {"512px": 512, "1K": 1024, "2K": 1440, "4K": 2160}
VIDEO_TIER_SHORT_EDGE: dict[str, int] = {"480p": 480, "720p": 720, "1080p": 1080, "4K": 2160}

_DEFAULT_ASPECT: tuple[int, int] = (9, 16)

_WH_RE = re.compile(r"^\s*(\d+)\s*[xX×*]\s*(\d+)\s*$")
_RATIO_SEP_RE = re.compile(r"[:：]")


def parse_pixel_size(value: str) -> tuple[int, int] | None:
    """解析明确的像素宽高，保留宽高顺序。"""
    match = _WH_RE.match(value)
    if not match:
        return None
    try:
        width, height = map(int, match.groups())
    except ValueError:
        return None
    return (width, height) if width > 0 and height > 0 else None


def parse_aspect_ratio(aspect_ratio: str, *, strict: bool = False) -> tuple[int, int]:
    """把比例约简成互质整数。非法值默认回退到 9:16，严格模式下抛出 ValueError。"""
    try:
        parts = _RATIO_SEP_RE.split(aspect_ratio.strip())
        if len(parts) != 2:
            raise ValueError(aspect_ratio)
        aw, ah = int(parts[0]), int(parts[1])
        if aw <= 0 or ah <= 0:
            raise ValueError(aspect_ratio)
    except AttributeError, ValueError:
        if strict:
            raise ValueError(aspect_ratio) from None
        logger.warning("无法解析 aspect_ratio=%r，回退默认 %d:%d", aspect_ratio, *_DEFAULT_ASPECT)
        return _DEFAULT_ASPECT
    g = math.gcd(aw, ah)
    return aw // g, ah // g


def aspect_size(
    aspect_ratio: str,
    short_edge: int,
    *,
    round_to: int = 16,
    round_down: bool = False,
    max_long_edge: int | None = None,
    min_total_pixels: int | None = None,
    max_total_pixels: int | None = None,
    max_ratio: float | None = None,
    strict: bool = False,
) -> tuple[int, int]:
    """按比例 + 短边目标算出精确遵循比例、且被 ``round_to`` 整除的 ``(宽, 高)``。

    合法尺寸 = ``(aw·round_to·t, ah·round_to·t)``（``aw:ah`` 为约简比例，``t`` 正整数）
    → 比例零偏差、长宽均被 ``round_to`` 整除。``t`` 取使短边最接近 ``short_edge`` 的值，
    再受 ``max_long_edge`` / ``max_total_pixels`` 夹取（取更严者），下限 ``t≥1``——即便
    最小合法尺寸超出约束也不取 0，留最小合法尺寸由上游/API 判定。

    - ``max_long_edge``：长边像素上限（如 gpt-image-2 的 4K=3840；qwen-edit 单边 2048）。
    - ``min_total_pixels``：总像素下限，按完整的比例单位向上取整。
    - ``max_total_pixels``：总像素预算上限（如 DashScope 标准 2048²、4K 4096²）。
    - ``max_ratio``：后端支持的最极端比例（gpt-image-2=3 即 1:3~3:1，DashScope=8 即
      1:8~8:1）；默认仅记录越界警告。
    - ``strict``：比例非法、越界或无精确解时抛出 ValueError。
    """
    aw, ah = parse_aspect_ratio(aspect_ratio, strict=strict)

    if max_ratio is not None:
        ratio = max(aw / ah, ah / aw)
        if ratio > max_ratio + 1e-9:
            if strict:
                raise ValueError(aspect_ratio)
            logger.warning(
                "aspect_ratio=%s 比例 %.2f 超出后端支持上限 %.2f，可能被 API 拒绝或裁剪",
                aspect_ratio,
                ratio,
                max_ratio,
            )

    short_comp = min(aw, ah)
    long_comp = max(aw, ah)
    short_unit = round_to * short_comp

    unit_pixels = aw * ah * round_to * round_to
    min_t = math.isqrt((min_total_pixels - 1) // unit_pixels) + 1 if min_total_pixels else 1
    t = max(min_t, short_edge // short_unit if round_down else round(short_edge / short_unit))
    if max_long_edge is not None:
        t = min(t, max_long_edge // (round_to * long_comp))
    if max_total_pixels is not None:
        t = min(t, math.isqrt(max_total_pixels // unit_pixels))
    if strict and t < min_t:
        raise ValueError(aspect_ratio)
    t = max(1, t)
    return aw * round_to * t, ah * round_to * t


def resolution_to_short_edge(
    resolution: str | None,
    *,
    tier_map: dict[str, int],
    default_short: int = DEFAULT_SHORT_EDGE,
) -> int:
    """把分辨率规范化成「短边像素」。

    - ``None`` / 空串 → ``default_short``
    - 档位词（大小写不敏感，如 ``"2K"`` / ``"720p"``）→ 查 ``tier_map``
    - 自定义 ``"宽*高"`` → 取 ``min(宽, 高)``，**剥离其自带比例**（比例只由 aspect_ratio 决定）
    - 纯数字 → 直接当短边
    - 无法解析 → ``default_short`` + warn
    """
    if resolution is None:
        return default_short
    s = resolution.strip()
    if not s:
        return default_short

    norm = {k.lower(): v for k, v in tier_map.items()}
    if s.lower() in norm:
        return norm[s.lower()]

    size = parse_pixel_size(s)
    if size is not None:
        return min(size)

    if s.isdecimal():
        try:
            return int(s)
        except ValueError:  # 超出 Python 十进制整数长度限制
            pass

    logger.warning("无法解析 resolution=%r，回退默认短边 %d", resolution, default_short)
    return default_short


def short_edge_to_resolution(short_edge: int, *, tier_map: dict[str, int]) -> str:
    """把短边像素说成一句展示文字：恰好命中某一档就报档位词，否则报像素本身。

    :func:`resolution_to_short_edge` 的展示侧逆向。档位是离散的，任意短边未必落在某一档上
    （workflow 作者调的 848 不是 720p 也不是 1080p），而这句话出现的地方是「不选档位会得到
    什么」——把 848 说成最近的 720p 会让用户以为选中那一档能得到同一份画面，实际短边会从 848
    变成 720。故只在字面相等时才借档位词，其余报实际短边，用户至少看见的是真实数字。
    """
    for tier, edge in tier_map.items():
        if edge == short_edge:
            return tier
    return f"{short_edge}px"
