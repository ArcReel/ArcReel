"""Paths shared by market manifests and portable skill copies."""

import ntpath
import unicodedata
from collections.abc import Sequence

IGNORED = frozenset(
    {".git", "metadata.json", ".DS_Store", "__pycache__", "__pypackages__", ".venv", "node_modules", ".pytest_cache"}
)


def ignored(name: str) -> bool:
    return name in IGNORED or name.endswith(".pyc")


def has_scripts(paths: Sequence[str]) -> bool:
    return any("scripts" in path.casefold().split("/")[:-1] for path in paths)


def valid_skill_paths(paths: Sequence[str]) -> bool:
    if any(ignored(part) for path in paths for part in path.split("/")):
        return False
    names = {unicodedata.normalize("NFC", path).casefold() for path in paths}
    if "SKILL.md" not in paths or len(names) != len(paths):
        return False
    for name in names:
        parts = name.split("/")
        if len(parts) > 32 or any(
            not part
            or part in {".", "..", ".git"}
            or ntpath.isreserved(part)
            or "\\" in part
            or part.startswith(".project.")
            for part in parts
        ):
            return False
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            return False
    return True
