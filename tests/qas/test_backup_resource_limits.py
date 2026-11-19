"""Check bounded backup memory and child process failure recovery."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import sys
import tracemalloc

import pytest

import gustaw_rag_worker.backup as backup_module
from gustaw_rag_worker.backup import BackupError, SubprocessExecutor, _copy_artifact


def test_large_artifact_copy_uses_bounded_memory(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    root.mkdir()
    content = b"a" * (1024 * 1024)
    digest_builder = hashlib.sha256()
    temporary = root / "source"
    with temporary.open("wb") as stream:
        for _ in range(32):
            stream.write(content)
            digest_builder.update(content)
    digest = digest_builder.hexdigest()
    original = root / digest[:2] / digest
    original.parent.mkdir()
    temporary.rename(original)
    destination = tmp_path / "copied"
    tracemalloc.start()
    try:
        _copy_artifact(root, digest, destination)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024
    assert destination.stat().st_size == 32 * 1024 * 1024
    with destination.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == digest


def test_child_output_is_bounded_and_timeout_terminates_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup_module, "COMMAND_OUTPUT_MAX_BYTES", 1024)
    with pytest.raises(BackupError, match="output exceeds"):
        asyncio.run(SubprocessExecutor().run((sys.executable, "-c", "print('a' * 65536)"), cwd=tmp_path, environment={}))
    monkeypatch.setattr(backup_module, "COMMAND_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(BackupError, match="time limit"):
        asyncio.run(SubprocessExecutor().run((sys.executable, "-c", "import time; time.sleep(60)"), cwd=tmp_path, environment={}))
