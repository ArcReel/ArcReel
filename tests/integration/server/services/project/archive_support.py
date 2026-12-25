import json
import zipfile
from collections.abc import Callable
from pathlib import Path

from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME


def rewrite_archive_manifest(archive_path: Path, target_path: Path, mutate: Callable[[dict], object]) -> None:
    with zipfile.ZipFile(archive_path) as source, zipfile.ZipFile(target_path, "w") as target:
        for member in source.infolist():
            content = source.read(member)
            if member.filename == f"demo/{ARCHIVE_MANIFEST_NAME}":
                envelope = json.loads(content)
                mutate(envelope)
                content = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
            target.writestr(member, content)
