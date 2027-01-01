import json
import shutil
import zipfile
from collections.abc import Callable
from pathlib import Path

from lib.project.project_manager import ProjectManager
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME, ProjectArchiveService


def write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def rewrite_archive_manifest(archive_path: Path, target_path: Path, mutate: Callable[[dict], object]) -> None:
    with zipfile.ZipFile(archive_path) as source, zipfile.ZipFile(target_path, "w") as target:
        for member in source.infolist():
            content = source.read(member)
            if member.filename == f"demo/{ARCHIVE_MANIFEST_NAME}":
                envelope = json.loads(content)
                mutate(envelope)
                content = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
            target.writestr(member, content)


def round_trip_sheets(pm: ProjectManager, tmp_path: Path, *, scope: str, envelope: bool) -> None:
    service = ProjectArchiveService(pm)
    archive_path, _ = service.export_project("demo", scope=scope)
    if not envelope:
        stripped = tmp_path / "stripped.zip"
        rewrite_archive_manifest(archive_path, stripped, lambda data: data.pop("artifact_manifest"))
        archive_path = stripped
    shutil.rmtree(pm.get_project_path("demo"))
    service.import_project_archive(archive_path, uploaded_filename="demo.zip")
