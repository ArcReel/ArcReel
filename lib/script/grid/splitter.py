"""Grid image splitter utilities."""

from itertools import pairwise

from PIL import Image


def center_crop_to_ratio(img: Image.Image, target_ratio: str) -> Image.Image:
    """Crop image from center to match the target aspect ratio.

    Args:
        img: Source PIL image.
        target_ratio: Aspect ratio string like "16:9" or "9:16".

    Returns:
        Cropped image with the desired aspect ratio.
    """
    w_str, h_str = target_ratio.split(":")
    w_ratio = float(w_str)
    h_ratio = float(h_str)

    w, h = img.size
    current_ratio = w / h
    target = w_ratio / h_ratio

    if abs(current_ratio - target) < 0.01:
        return img

    if current_ratio > target:
        new_w = int(h * target)
        left = (w - new_w) // 2
        return img.crop((left, 0, left + new_w, h))
    new_h = int(w / target)
    top = (h - new_h) // 2
    return img.crop((0, top, w, top + new_h))


def _panel_ranges(image: Image.Image, count: int, *, vertical: bool) -> list[tuple[int, int]] | None:
    length, across = image.size if vertical else image.size[::-1]
    step = length // count
    radius = int(step * 0.06)
    if radius < 1:
        return None

    def divider(center: int) -> tuple[int, int] | None:
        start = max(0, center - 2 * radius)
        end = min(length, center + 2 * radius + 1)
        samples = min(256, across)
        if vertical:
            strip = image.crop((start, 0, end, across)).resize((end - start, samples), Image.Resampling.BILINEAR)
            strip = strip.transpose(Image.Transpose.TRANSPOSE)
        else:
            strip = image.crop((0, start, across, end)).resize((samples, end - start), Image.Resampling.BILINEAR)
        data = strip.tobytes()

        tolerance = 18

        def contrasts(a: list[float], b: list[float]) -> bool:
            return any(abs(x - y) > tolerance for x, y in zip(a, b, strict=True))

        colors: list[list[float]] = []
        boundaries = [0]
        solid: list[bool] = []
        for offset in range(0, len(data), samples * 3):
            line = data[offset : offset + samples * 3]
            channels = [line[c::3] for c in range(3)]
            color = [sum(values) / samples for values in channels]
            uniform = all(max(values) - min(values) <= tolerance for values in channels)
            if colors and (uniform != solid[-1] or (uniform and contrasts(color, colors[-1]))):
                boundaries.append(len(colors))
            colors.append(color)
            solid.append(uniform)
        boundaries.append(len(colors))

        def neighbor_contrasts(index: int, band_color: list[float]) -> bool:
            offset = index * samples * 3
            line = data[offset : offset + samples * 3]
            return any(abs(value - mean) > tolerance for c, mean in enumerate(band_color) for value in line[c::3])

        candidates = []
        for lo, hi in pairwise(boundaries):
            if not solid[lo] or hi - lo > radius or abs(start + (lo + hi - 1) / 2 - center) > radius:
                continue
            band_color = [sum(channel) / (hi - lo) for channel in zip(*colors[lo:hi], strict=True)]
            if lo and not neighbor_contrasts(lo - 1, band_color):
                continue
            if hi < len(colors) and not neighbor_contrasts(hi, band_color):
                continue
            candidates.append((start + lo, start + hi))
        return min(
            candidates,
            key=lambda band: (abs((band[0] + band[1] - 1) / 2 - center), -(band[1] - band[0])),
            default=None,
        )

    edges = []
    left = divider(0)
    first = left[1] if left and left[0] == 0 else 0
    for i in range(1, count):
        band = divider(i * step)
        if band is None:
            return None
        edges.append((first, band[0]))
        first = band[1]
    right = divider(length - 1)
    edges.append((first, right[0] if right and right[1] == length else length))
    return edges


def split_grid_image(
    grid_image: Image.Image,
    rows: int,
    cols: int,
    video_aspect_ratio: str,
    edge_margin: float = 0.01,
) -> list[Image.Image]:
    """Return row-major crops, using equal cells with edge_margin if a divider is missing."""
    rgb = grid_image if grid_image.mode == "RGB" else grid_image.convert("RGB")
    xs = _panel_ranges(rgb, cols, vertical=True)
    ys = _panel_ranges(rgb, rows, vertical=False)
    if xs is None or ys is None or rows * cols == 1:
        w, h = grid_image.width // cols, grid_image.height // rows
        dx, dy = int(w * edge_margin), int(h * edge_margin)
        xs = [(i * w + dx, (i + 1) * w - dx) for i in range(cols)]
        ys = [(i * h + dy, (i + 1) * h - dy) for i in range(rows)]
    return [
        center_crop_to_ratio(grid_image.crop((x0, y0, x1, y1)), video_aspect_ratio) for y0, y1 in ys for x0, x1 in xs
    ]
