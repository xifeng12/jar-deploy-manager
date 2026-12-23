"""Extract the pinned native Windows x64 rsync client without installing anything."""
import hashlib
import io
import os
import sys
import urllib.request
from pathlib import Path
from zipfile import ZipFile

TAG = "v3.5.0-gdeeda96f"
PROJECT = "https://github.com/nuket/rsync-windows"
ARCHIVE = f"{PROJECT}/releases/download/{TAG}/rsync-windows-x64.zip"
SHA256 = "e9140f0c034d49079099ea7eed4203b2f6d17aa310d33f95629f52a5c5386a62"


def bundle(destination):
    local = os.environ.get("RSYNC_WINDOWS_ARCHIVE")
    if local:
        data = Path(local).read_bytes()
    else:
        with urllib.request.urlopen(ARCHIVE, timeout=90) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Windows rsync archive checksum mismatch")
    destination.mkdir(parents=True, exist_ok=True)
    with ZipFile(io.BytesIO(data)) as archive:
        for name in ("rsync.exe", "COPYING.txt"):
            (destination / name).write_bytes(archive.read(name))
    (destination / "SOURCE.txt").write_text(
        f"Unmodified rsync.exe from {ARCHIVE}\n"
        f"Upstream archive SHA-256: {SHA256}\n"
        f"License: GPLv3 or later (see COPYING.txt)\n"
        f"Corresponding source and build instructions: {PROJECT}/tree/{TAG}\n"
        f"Source download: {PROJECT}/archive/refs/tags/{TAG}.zip\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    bundle(Path(sys.argv[1]))
