#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <target_dir> [--init-git]"
  echo "Example: $0 ../ArcReel --init-git"
  exit 1
fi

TARGET_DIR="$1"
INIT_GIT="false"
if [[ "${2:-}" == "--init-git" ]]; then
  INIT_GIT="true"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -e "${TARGET_DIR}" || -L "${TARGET_DIR}" ]]; then
  echo "Error: target path already exists: ${TARGET_DIR}"
  exit 1
fi

# Use one recursive filter on every platform, before any private files are copied.
python3 - "${SOURCE_DIR}" "${TARGET_DIR}" <<'PYTHON'
import shutil
import sys
from pathlib import Path

source = Path(sys.argv[1]).resolve()
target = Path(sys.argv[2]).resolve()
if source in target.parents or target == source:
    sys.exit("Error: target must be outside the template directory")

exclude = shutil.ignore_patterns(".git", ".idea", ".venv", "__pycache__", "*.pyc", ".DS_Store", ".env")

def ignore(directory, names):
    ignored = exclude(directory, names)
    if Path(directory) == source:
        ignored.update(("projects", "logs", "vertex_keys"))
    return ignored

shutil.copytree(source, target, symlinks=True, ignore=ignore)
PYTHON

if [[ "${INIT_GIT}" == "true" ]]; then
  (
    cd "${TARGET_DIR}"
    git init >/dev/null
    git add .
    git commit -m "chore: initialize project from template" >/dev/null
  )
fi

echo "Done: ${TARGET_DIR}"
echo "Next steps:"
echo "  1) cd ${TARGET_DIR}"
echo "  2) cp .env.example .env"
echo "  3) uv sync"
