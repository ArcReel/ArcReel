"""Run one round-robin shard of pytest files."""

import argparse
import re
import subprocess
import sys
from pathlib import Path


def shard_files(root: Path, shard_index: int, shard_total: int) -> list[Path]:
    if shard_total < 1 or not 1 <= shard_index <= shard_total:
        raise ValueError(f"invalid shard {shard_index}/{shard_total}, expected 1 <= index <= total")

    files = sorted(
        (
            path
            for path in root.rglob("*.py")
            if path.is_file() and (path.name.startswith("test_") or path.name.endswith("_test.py"))
        ),
        key=lambda path: path.relative_to(root).as_posix(),
    )
    selected = files[shard_index - 1 :: shard_total]
    if not selected:
        raise ValueError(f"empty shard {shard_index}/{shard_total} under {root}")
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("shard", metavar="INDEX/TOTAL")
    parser.add_argument("pytest_args", nargs="*")
    args = parser.parse_args(argv)

    match = re.fullmatch(r"([0-9]+)/([0-9]+)", args.shard)
    if not match:
        parser.error(f"invalid shard {args.shard!r}, expected INDEX/TOTAL")
    try:
        selected = shard_files(args.root, int(match[1]), int(match[2]))
    except ValueError as exc:
        parser.error(str(exc))

    return subprocess.run([sys.executable, "-m", "pytest", *selected, *args.pytest_args], check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
