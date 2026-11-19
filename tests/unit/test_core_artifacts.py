"""Check immutable artifact storage and path containment."""
from pathlib import Path

import pytest

from gustaw_rag_worker.artifacts import ArtifactError, FileArtifactStore


def test_artifact_roundtrip_and_corruption(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path / "artifacts")
    digest = store.put(b"immutable evidence")
    assert store.put(b"immutable evidence") == digest
    assert store.read(digest) == b"immutable evidence"
    (store.root / digest[:2] / digest).write_bytes(b"corrupt")
    with pytest.raises(ArtifactError, match="integrity"):
        store.read(digest)
    with pytest.raises(ArtifactError, match="integrity"):
        store.put(b"immutable evidence")


def test_artifact_containment(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ArtifactError, match="symbolic"):
        FileArtifactStore(linked)
    store = FileArtifactStore(tmp_path / "artifacts")
    with pytest.raises(ArtifactError, match="digest"):
        store.read("../../outside")
