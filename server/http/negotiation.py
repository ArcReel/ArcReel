"""Parse the weighted token lists used by Accept-Encoding and Accept-Language."""

from collections.abc import Iterable, Iterator


def weighted_tokens(values: Iterable[str]) -> Iterator[tuple[str, float]]:
    for value in values:
        for entry in value.lower().split(","):
            token, _, params = entry.partition(";")
            token = token.strip()
            if not token:
                continue
            quality = 1.0
            if params:
                name, _, weight = params.partition("=")
                if name.strip() != "q":
                    continue
                try:
                    quality = float(weight)
                except ValueError:
                    continue
                if not 0 <= quality <= 1:
                    continue
            yield token, quality


def accepts_gzip(values: Iterable[str]) -> bool:
    weights = dict(weighted_tokens(values))
    quality = weights.get("gzip", weights.get("*", 0))
    return quality > 0 and quality >= weights.get("identity", 0)
