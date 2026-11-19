"""Store immutable content with durable, atomic publication."""
from __future__ import annotations

import hashlib
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Protocol


class ArtifactError(RuntimeError):
    pass


class ArtifactStore(Protocol):
    def put(self, content: bytes) -> str: ...
    def read(self, digest: str) -> bytes: ...


class FileArtifactStore:
    def __init__(self, root: Path) -> None:
        if not root.is_absolute() or ".." in root.parts:
            raise ArtifactError("Artifact root must be absolute")
        self.root: Path = root
        self._check_parents(root)
        missing: list[Path] = []
        for parent in (root, *root.parents):
            if parent.exists():
                break
            missing.append(parent)
        root.mkdir(parents=True, exist_ok=True)
        self._check_parents(root)
        for created in reversed(missing):
            descriptor = os.open(created.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    @staticmethod
    def _check_parents(path: Path) -> None:
        for current in (path, *path.parents):
            if current.is_symlink():
                raise ArtifactError("Artifact path contains a symbolic link")

    def _path(self, digest: str) -> Path:
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ArtifactError("Invalid artifact digest")
        path = self.root / digest[:2] / digest
        self._check_parents(path)
        return path

    def put(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        destination = self._path(digest)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        self._check_parents(destination)
        root_descriptor = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(root_descriptor)
        finally:
            os.close(root_descriptor)
        temporary = destination.parent / f".write-{uuid.uuid4().hex}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, destination, follow_symlinks=False)
            except FileExistsError:
                if self.read(digest) != content:
                    raise ArtifactError("Existing artifact failed integrity validation") from None
            directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)
        return digest

    def read(self, digest: str) -> bytes:
        path = self._path(digest)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ArtifactError("Artifact is not a regular file")
            content = stream.read()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ArtifactError("Artifact failed integrity validation")
        return content
