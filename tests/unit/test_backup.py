"""Check backup failure gates and private subprocess credential transport."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from typing import cast
from unittest.mock import create_autospec

import pytest
from pydantic import SecretStr

from gustaw_rag_worker.artifacts import FileArtifactStore
from gustaw_rag_worker.backup import BackupError, BackupManager, CommandResult, SubprocessExecutor
from gustaw_rag_worker.config import AppConfig, load_config
from gustaw_rag_worker.contracts import BackupSnapshot
from gustaw_rag_worker.credentials import CredentialProvider, SecretBundle
from gustaw_rag_worker.repository import PostgresRepository
from gustaw_rag_worker.storage import LinuxStorageProbe, MountIdentity, StorageChecker, StorageError, StorageProbe

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"
SECRET: str = "fixture-private-no-authority"


def configuration(root: Path) -> AppConfig:
    config = load_config(EXAMPLE, production=False)
    storage = config.storage.model_copy(update={"data_root": str(root / "primary"), "backup_root": str(root / "backup"),
                                                "primary_uuid": "primary-uuid", "backup_uuid": "backup-uuid",
                                                "primary_marker": "primary", "backup_marker": "backup", "minimum_free_bytes": 1})
    backup = config.backup.model_copy(update={"enabled": True, "repository": str(root / "backup" / "borg" / "gustaw_rag_worker"),
                                             "staging_root": str(root / "primary" / "staging")})
    credentials = config.credentials.model_copy(update={"provider": "config"})
    return config.model_copy(update={"example_only": False, "storage": storage, "backup": backup, "credentials": credentials})


class ContractExecutor(SubprocessExecutor):
    def __init__(self, *, fail: str = "", corrupt: bool = False) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.fail: str = fail
        self.corrupt: bool = corrupt
        self.snapshot: Path | None = None
        self.observed_pgpass: bool = False
        self.observed_fd: bool = False

    async def run(self, arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
                  pass_fds: tuple[int, ...] = ()) -> CommandResult:
        self.commands.append(arguments)
        assert SECRET not in repr(arguments) + repr(environment)
        assert "PGPASSWORD" not in environment and "BORG_PASSPHRASE" not in environment
        if arguments[0] == "pg_dump":
            path = Path(environment["PGPASSFILE"])
            assert path.stat().st_mode & 0o777 == 0o600
            assert SECRET in path.read_text()
            self.observed_pgpass = True
            (cwd / "database.dump").write_bytes(b"fixture-database-dump")
        elif arguments[0] == "borg":
            descriptor = int(environment["BORG_PASSPHRASE_FD"])
            assert pass_fds == (descriptor,)
            assert os.read(descriptor, 4096).decode() == SECRET
            self.observed_fd = True
            if arguments[1] == "create":
                self.snapshot = cwd
            if arguments[1] == "extract":
                assert self.snapshot is not None
                shutil.copytree(self.snapshot, cwd, dirs_exist_ok=True)
                if self.corrupt:
                    (cwd / "database.dump").write_bytes(b"corrupt")
        return CommandResult(2 if self.fail and self.fail in arguments else 0)


def manager(root: Path, executor: ContractExecutor) -> BackupManager:
    config = configuration(root)
    provider_mock = create_autospec(CredentialProvider, instance=True)
    provider_mock.resolve.return_value = SecretBundle(fields={"password": SecretStr(SECRET), "passphrase": SecretStr(SECRET)}, provider_revision="fixture")
    provider = cast(CredentialProvider, provider_mock)
    artifact_store = FileArtifactStore(root / "primary" / "artifacts")
    digest = artifact_store.put(b"durable original")
    repository_mock = create_autospec(PostgresRepository, instance=True)
    repository_mock.schema = "rag"

    @asynccontextmanager
    async def snapshot() -> AsyncIterator[BackupSnapshot]:
        yield BackupSnapshot(snapshot_id="00000001-00000001-1", artifact_hashes=(digest,), index_generation=3)

    repository_mock.backup_snapshot.side_effect = snapshot
    checker_mock = create_autospec(StorageChecker, instance=True)
    checker_mock.check.return_value = (MountIdentity(root / "primary", root.stat().st_dev, "primary", "uuid-one"),)
    checker = cast(StorageChecker, checker_mock)
    return BackupManager(config, provider, cast(PostgresRepository, repository_mock), artifact_store,
                         executor=executor, storage_checker=checker)


def test_backup_verifies_before_retention_and_preserves_no_plaintext_secrets(tmp_path: Path) -> None:
    executor = ContractExecutor()
    backup = manager(tmp_path, executor)
    result = asyncio.run(backup.backup_now())
    assert result.credential_recovery_ready is False
    commands = [command[1] for command in executor.commands if command[0] == "borg"]
    assert commands == ["create", "check", "extract", "prune", "compact"]
    prune = next(command for command in executor.commands if command[1] == "prune")
    assert prune[prune.index("--glob-archives") + 1] == "gustaw_rag_worker-*"
    assert executor.observed_pgpass and executor.observed_fd
    assert not list(backup.staging_root.glob(".pgpass-*"))
    status = json.loads((backup.staging_root / "status.json").read_bytes())
    assert status["state"] == "verified" and status["last_success_at"]
    for path in backup.staging_root.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes()


@pytest.mark.parametrize("failure", ("create", "check", "extract"))
def test_backup_failure_suppresses_retention_and_preserves_stage(tmp_path: Path, failure: str) -> None:
    executor = ContractExecutor(fail=failure)
    backup = manager(tmp_path, executor)
    with pytest.raises(BackupError):
        asyncio.run(backup.backup_now())
    assert not any("prune" in command or "compact" in command for command in executor.commands)
    manifests = list(backup.staging_root.glob("gustaw_rag_worker-*/manifest.json"))
    assert len(manifests) == 1
    assert json.loads((backup.staging_root / "status.json").read_bytes())["state"] == "failed"
    assert not list(backup.staging_root.glob(".pgpass-*"))


def test_corrupt_extraction_suppresses_retention(tmp_path: Path) -> None:
    executor = ContractExecutor(corrupt=True)
    with pytest.raises(BackupError, match="hash"):
        asyncio.run(manager(tmp_path, executor).backup_now())
    assert not any("prune" in command for command in executor.commands)


def test_subprocess_executor_passes_private_fd_without_secret_environment(tmp_path: Path) -> None:
    descriptor = os.memfd_create("fixture", flags=os.MFD_CLOEXEC)
    try:
        os.write(descriptor, SECRET.encode())
        os.lseek(descriptor, 0, os.SEEK_SET)
        result = asyncio.run(SubprocessExecutor().run((sys.executable, "-c", "import os; print(len(os.read(int(os.environ['PRIVATE_FD']), 4096)))"),
                                                       cwd=tmp_path, environment={"PRIVATE_FD": str(descriptor)}, pass_fds=(descriptor,)))
        assert result.returncode == 0 and result.stdout.strip() == str(len(SECRET)).encode()
    finally:
        os.close(descriptor)


def test_storage_rejects_same_physical_disk_and_missing_mount(tmp_path: Path) -> None:
    config = configuration(tmp_path).storage
    probe_mock = create_autospec(StorageProbe, instance=True)
    probe_mock.inspect.side_effect = (MountIdentity(Path(config.data_root), 1, "disk", "uuid-one"),
                                      MountIdentity(Path(config.backup_root), 2, "disk", "uuid-two"))
    with pytest.raises(StorageError, match="different physical"):
        StorageChecker(config, cast(StorageProbe, probe_mock)).check(require_backup=True)
    missing = tmp_path / "absent"
    with pytest.raises(StorageError):
        LinuxStorageProbe().inspect(missing, "uuid-one", "marker", 1)
    assert not missing.exists()


def test_dummy_configuration_fails_before_backup_executable(tmp_path: Path) -> None:
    executor = ContractExecutor()
    backup = manager(tmp_path, executor)
    backup.config = load_config(EXAMPLE, production=False)
    with pytest.raises(ValueError, match="Example"):
        asyncio.run(backup.backup_now())
    assert not executor.commands


def test_restore_rejects_production_paths_and_database_before_execution(tmp_path: Path) -> None:
    executor = ContractExecutor()
    backup = manager(tmp_path, executor)
    with pytest.raises(BackupError, match="explicit isolated"):
        asyncio.run(backup.restore("gustaw_rag_worker-test", tmp_path / "restore", backup.config.database))
    with pytest.raises(BackupError, match="separate from production"):
        asyncio.run(backup.restore("gustaw_rag_worker-test", Path(backup.config.storage.data_root) / "restore", backup.config.database, isolated=True))
    with pytest.raises(BackupError, match="database must be separate"):
        asyncio.run(backup.restore("gustaw_rag_worker-test", tmp_path / "restore", backup.config.database, isolated=True))
    assert not executor.commands


def test_linux_storage_matches_marker_uuid_mount_and_physical_parent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gustaw_rag_worker.storage import MARKER_NAME

    root = tmp_path / "mounted"
    root.mkdir()
    (root / MARKER_NAME).write_text("primary-marker\n")
    uuid_directory = tmp_path / "uuids"
    uuid_directory.mkdir()
    (uuid_directory / "primary-uuid").symlink_to("../../disk-one")
    physical = tmp_path / "sys" / "disk-one"
    partition = physical / "disk-one1"
    partition.mkdir(parents=True)
    (partition / "partition").write_text("1")
    (physical / "device").mkdir()
    device = root.stat().st_dev
    number = f"{os.major(device)}:{os.minor(device)}"
    mountinfo = f"10 1 {number} / {root} rw - ext4 /dev/disk-one rw\n"
    original_read = Path.read_text
    original_resolve = Path.resolve

    def read_text(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if path == Path("/proc/self/mountinfo"):
            return mountinfo
        return original_read(path, encoding=encoding, errors=errors)

    def resolve(path: Path, strict: bool = False) -> Path:
        if path == Path("/sys/dev/block") / number:
            return partition
        return original_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "resolve", resolve)
    probe = LinuxStorageProbe(uuid_directory)
    identity = probe.inspect(root, "primary-uuid", "primary-marker", 1)
    assert identity.physical_device == str(physical) and identity.device == device
    (root / MARKER_NAME).write_text("wrong-marker")
    with pytest.raises(StorageError, match="marker"):
        probe.inspect(root, "primary-uuid", "primary-marker", 1)
    (root / MARKER_NAME).write_text("primary-marker")
    mountinfo = f"10 1 {number} / {root} rw - ext4 /dev/wrong-disk rw\n"
    with pytest.raises(StorageError, match="not mounted"):
        probe.inspect(root, "primary-uuid", "primary-marker", 1)
    (root / MARKER_NAME).unlink()
    (root / MARKER_NAME).symlink_to(tmp_path / "external")
    with pytest.raises(StorageError):
        probe.inspect(root, "primary-uuid", "primary-marker", 1)


def test_backup_schedule_uses_recovery_point_and_catches_up_after_failure(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    executor = ContractExecutor()
    backup = manager(tmp_path, executor)
    assert backup.status()["backup_due"] is True
    completed = asyncio.run(backup.backup_if_due())
    assert completed is not None
    recovery_point = datetime.fromisoformat(completed.recovery_point_at)
    assert backup.status(recovery_point + timedelta(seconds=1))["backup_due"] is False
    count = len(executor.commands)
    assert asyncio.run(backup.backup_if_due()) is None
    assert len(executor.commands) == count
    later = recovery_point + timedelta(seconds=backup.config.backup.interval_seconds)
    assert backup.status(later)["backup_due"] is True
    backup._status("failed", archive="gustaw_rag_worker-failed")
    status = backup.status(later)
    assert status["recovery_point_at"] == completed.recovery_point_at
    assert status["last_success_at"] and status["last_failure_at"]
    assert status["backup_age_seconds"] == backup.config.backup.interval_seconds
    assert status["credential_recovery_ready"] is False
    status_path = backup.staging_root / "status.json"
    status_path.write_text('{"recovery_point_at":"invalid"}')
    assert backup.status()["backup_due"] is True
    with pytest.raises(BackupError, match="aware timestamp"):
        backup.status(datetime.now(timezone.utc).replace(tzinfo=None))
