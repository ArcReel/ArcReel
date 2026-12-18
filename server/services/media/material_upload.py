"""Single-use project uploads. Only the HTTP and MCP adapters see the bearer token."""

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import BinaryIO

from lib.material.materials import media_type_for
from lib.material.storage import normalize_media_extension

TTL_SECONDS = 600


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _directory(root: Path) -> Path:
    directory = root / "runtime" / "material-upload-tickets"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for child in directory.iterdir():
        if not re.fullmatch(r"(?:claimed-)?[a-f0-9]{32}", child.name):
            continue
        try:
            if child.stat().st_mtime < time.time() - TTL_SECONDS:
                shutil.rmtree(child, ignore_errors=True)
        except FileNotFoundError:
            continue
    return directory


def stage_upload(root: Path, project: str, user: str, binding: str, filename: str, stream: BinaryIO) -> dict:
    filename = Path(filename.replace("\\", "/")).name
    extension = normalize_media_extension(Path(filename).suffix)
    media_type_for(extension)
    ticket = uuid.uuid4().hex
    folder = _directory(root) / ticket
    folder.mkdir(mode=0o700)
    try:
        with (folder / ("upload" + extension)).open("xb") as out:
            shutil.copyfileobj(stream, out)
        expires = time.time() + TTL_SECONDS
        (folder / "record.json").write_text(
            json.dumps(
                {
                    "project": project,
                    "user": user,
                    "binding": binding,
                    "filename": filename,
                    "extension": extension,
                    "expires": expires,
                }
            )
        )
        return {"upload_ticket": ticket, "expires_at": expires}
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def claim_upload(root: Path, project: str, user: str, binding: str | None, ticket: str) -> tuple[Path, str]:
    if not binding or not re.fullmatch("[a-f0-9]{32}", ticket):
        raise ValueError("invalid upload ticket")
    directory = _directory(root)
    folder = directory / ticket
    record = json.loads((folder / "record.json").read_text())
    if record["expires"] <= time.time():
        shutil.rmtree(folder, ignore_errors=True)
        raise ValueError("expired upload ticket")
    if (project, user, binding) != (record["project"], record["user"], record["binding"]):
        raise ValueError("invalid upload ticket")
    claimed = directory / ("claimed-" + uuid.uuid4().hex)
    os.rename(folder, claimed)
    os.utime(claimed)
    return claimed / ("upload" + record["extension"]), record["filename"]
