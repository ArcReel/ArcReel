import errno
import os

import pytest

from lib.material.storage import ObjectLocator
from lib.project.file_view import RemoteFile, list_directory, open_project_file


def test_directory_size_prefers_concurrently_restored_files(tmp_path):
    stored = ObjectLocator(1, "bucket", "key")
    restored = tmp_path / "versions/videos/first.mp4"
    restored.parent.mkdir(parents=True)
    restored.write_bytes(b"local")
    remote = [
        RemoteFile("versions/videos/first.mp4", stored, "", size=10),
        RemoteFile("versions/videos/second.mp4", stored, "", size=10),
    ]
    [directory] = list_directory(tmp_path, remote=remote)
    assert directory.size == 15


def test_failed_identity_check_closes_opened_file(tmp_path, monkeypatch):
    (tmp_path / "note.txt").write_bytes(b"note")
    real_fstat = os.fstat
    opened = []

    def fail_check(fd):
        opened.append(fd)
        raise OSError("stat failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "supports_dir_fd", set())
        patch.setattr(os, "fstat", fail_check)
        with pytest.raises(OSError, match="stat failure"):
            open_project_file(tmp_path, "note.txt")
    [fd] = opened
    with pytest.raises(OSError, check=lambda exc: exc.errno == errno.EBADF):
        real_fstat(fd)
