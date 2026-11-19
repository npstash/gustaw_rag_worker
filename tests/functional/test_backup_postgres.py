"""Verify exported snapshots, real database dumps, and isolated recovery."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import json
from pathlib import Path
import shutil
import sqlite3
from typing import cast
from unittest.mock import Mock, create_autospec

from pydantic import SecretStr
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from gustaw_rag_worker.backup import BackupManager, CommandResult, SubprocessExecutor
from gustaw_rag_worker.artifacts import FileArtifactStore
from gustaw_rag_worker.config import load_config
from gustaw_rag_worker.credentials import CredentialProvider, SecretBundle
from gustaw_rag_worker.storage import MountIdentity, StorageChecker, StorageError
from gustaw_rag_worker.contracts import Principal, SourceEvent, SourceKind, SourcePage, OriginalReference
from gustaw_rag_worker.repository import PostgresRepository


class DatabaseExecutor(SubprocessExecutor):
    def __init__(self, archive_root: Path, binary: Path) -> None:
        self.commands: list[tuple[str, ...]] = []
        self.archive_root: Path = archive_root
        self.binary: Path = binary
        self.real: SubprocessExecutor = SubprocessExecutor()

    async def run(self, arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
                  pass_fds: tuple[int, ...] = ()) -> CommandResult:
        if arguments[0] in ("pg_dump", "pg_restore"):
            self.commands.append(arguments)
            return await self.real.run((str(self.binary / arguments[0]), *arguments[1:]), cwd=cwd,
                                       environment=environment, pass_fds=pass_fds)
        if arguments[1] == "create":
            shutil.copytree(cwd, self.archive_root)
        if arguments[1] == "extract":
            shutil.copytree(self.archive_root, cwd, dirs_exist_ok=True)
        self.commands.append(arguments)
        return CommandResult(0)


def manager(root: Path, executor: DatabaseExecutor) -> BackupManager:
    example = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"
    config = load_config(example, production=False)
    storage = config.storage.model_copy(update={"data_root": str(root / "primary"), "backup_root": str(root / "backup"),
                                                "primary_uuid": "primary-uuid", "backup_uuid": "backup-uuid",
                                                "primary_marker": "primary", "backup_marker": "backup", "minimum_free_bytes": 1})
    backup = config.backup.model_copy(update={"enabled": True, "repository": str(root / "backup" / "borg" / "gustaw_rag_worker"),
                                             "staging_root": str(root / "primary" / "staging")})
    config = config.model_copy(update={"example_only": False, "storage": storage, "backup": backup,
                                       "credentials": config.credentials.model_copy(update={"provider": "config"})})
    provider_mock = create_autospec(CredentialProvider, instance=True)
    provider_mock.resolve.return_value = SecretBundle(fields={"password": SecretStr("fixture-no-authority"),
                                                              "passphrase": SecretStr("fixture-no-authority")}, provider_revision="fixture")
    checker_mock = create_autospec(StorageChecker, instance=True)
    checker_mock.check.return_value = (MountIdentity(root / "primary", root.stat().st_dev, "primary", "uuid-one"),)
    checker_mock.check_backup.return_value = MountIdentity(root / "backup", root.stat().st_dev, "backup", "uuid-two")
    artifact_store = FileArtifactStore(root / "primary" / "artifacts")
    return BackupManager(config, cast(CredentialProvider, provider_mock), cast(PostgresRepository, create_autospec(PostgresRepository, instance=True)),
                         artifact_store, executor=executor, storage_checker=cast(StorageChecker, checker_mock))


def event() -> SourceEvent:
    return SourceEvent(source_id="source", account_id="account", event_key="event-one", native_id="native", action="upsert",
                       revision="revision", observed_at=datetime.now(timezone.utc), source_generation=1, kind=SourceKind.MAIL,
                       original_reference=OriginalReference(kind=SourceKind.MAIL, account_id="account", native_id="native",
                                                            display_name="Mail", uri_or_path="https://mail.test/message"))


def page(item: SourceEvent) -> SourcePage:
    return SourcePage(source_id="source", account_id="account", events=(item,), expected_cursor=None, next_cursor=None)


def pg_binary() -> Path:
    specification = find_spec("pgserver")
    if specification is None or specification.origin is None:
        raise RuntimeError("Install the pinned pgserver test dependency with run.sh test")
    return Path(specification.origin).parent / "pginstall" / "bin"


def configure_database(backup: BackupManager, postgres_url: str, schema: str) -> None:
    url = make_url(postgres_url)
    database = backup.config.database.model_copy(update={"host": url.query["host"], "port": int(cast(str, url.query["port"])),
                                                        "name": "postgres", "app_user": "postgres", "backup_user": "postgres",
                                                        "schema_name": schema})
    backup.config = backup.config.model_copy(update={"database": database})


def test_exported_snapshot_blocks_writer_and_real_dump_survives_release(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        engine = create_async_engine(postgres_url, hide_parameters=True)
        schema = "backup_" + uuid4().hex
        repository = PostgresRepository(engine, schema)
        executor = DatabaseExecutor(tmp_path / "archive", pg_binary())
        backup = manager(tmp_path, executor)
        configure_database(backup, postgres_url, schema)
        backup.repository = repository
        try:
            await repository.initialize()
            await repository.commit_page(page(event()))
            async with repository.backup_snapshot() as snapshot:
                writer = asyncio.create_task(repository.set_source_access("source", False))
                await asyncio.sleep(0.05)
                assert not writer.done()
                dump = tmp_path / "snapshot.dump"
                await backup._postgres("pg_dump", backup.config.database,
                                       ("--format=custom", "--schema", schema, "--snapshot", snapshot.snapshot_id, "--file", str(dump)), tmp_path)
                assert dump.stat().st_size > 0
                assert not writer.done()
            await asyncio.wait_for(writer, timeout=5)
            result = await executor.real.run((str(pg_binary() / "pg_restore"), "--list", str(dump)), cwd=tmp_path, environment={})
            assert result.returncode == 0 and schema.encode() in result.stdout
        finally:
            async with engine.begin() as connection:
                await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await engine.dispose()
    asyncio.run(run())


def test_backup_and_isolated_restore_invalidate_tokens_leases_and_access(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        engine = create_async_engine(postgres_url, hide_parameters=True)
        schema = "backup_" + uuid4().hex
        repository = PostgresRepository(engine, schema)
        target_name = "restore_" + uuid4().hex
        target_engine = create_async_engine(make_url(postgres_url).set(database=target_name), hide_parameters=True)
        executor = DatabaseExecutor(tmp_path / "archive", pg_binary())
        backup = manager(tmp_path, executor)
        configure_database(backup, postgres_url, schema)
        backup.repository = repository
        try:
            await repository.initialize()
            item = event()
            await repository.commit_page(page(item))
            lease = await repository.claim_job("worker", 120)
            assert lease is not None
            artifacts = backup.artifacts
            assert artifacts is not None
            digest = artifacts.put(b"captured source bytes")
            await repository.save_checkpoint(lease, "capture", digest)
            await repository.provision_principal("reader", "f" * 64, datetime.now(timezone.utc) + timedelta(days=1))
            await repository.grant("reader", "source")
            result = await backup.backup_now()
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await connection.execute(text(f"CREATE DATABASE {target_name}"))
            async with target_engine.begin() as connection:
                await connection.execute(text("CREATE EXTENSION vector"))
            target_database = backup.config.database.model_copy(update={"name": target_name})
            target = tmp_path / "isolated"
            restored = await backup.restore(result.archive, target, target_database, isolated=True)
            assert restored.recovery_ready is False and restored.tokens_revoked and restored.imports_paused
            assert (target / ".paused").is_file()
            target_repo = PostgresRepository(target_engine, schema)
            assert await target_repo.authenticate("f" * 64) is None
            assert await target_repo.source_status(Principal(principal_id="reader")) == ()
            assert (target / "artifacts" / digest[:2] / digest).read_bytes() == b"captured source bytes"
            async with target_engine.connect() as connection:
                rows = await connection.execute(text(f"SELECT owner,expires_at,fence,state FROM {schema}.jobs"))
                row = rows.one()
                assert row.owner is None and row.expires_at is None and row.fence > lease.fencing_token and row.state == "pending"
                sources = await connection.execute(text(f"SELECT status,last_access_at FROM {schema}.sources"))
                assert sources.one().status == "blocked_auth"
            release = json.loads((target / "RESTORE_REQUIRES_RELEASE_CHECKS.json").read_bytes())
            assert release["source_reconciliation_required"] and not release["credential_recovery_ready"]
        finally:
            await target_engine.dispose()
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await connection.execute(text(f"DROP DATABASE IF EXISTS {target_name} WITH (FORCE)"))
                await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await engine.dispose()
    asyncio.run(run())


class RealBorgExecutor(DatabaseExecutor):
    async def run(self, arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
                  pass_fds: tuple[int, ...] = ()) -> CommandResult:
        if arguments[0] != "borg":
            return await super().run(arguments, cwd=cwd, environment=environment, pass_fds=pass_fds)
        executable = shutil.which("borg")
        child_environment = dict(environment)
        if executable is not None:
            command = (executable, *arguments[1:])
        else:
            runtime = Path(__file__).resolve().parents[2] / ".local_assets/borg-runtime/root/usr/lib/python3/dist-packages"
            if not (runtime / "borg").is_dir():
                raise RuntimeError("Provide Borg in the test image or extract its distribution packages into .local_assets/borg-runtime")
            child_environment["PYTHONPATH"] = str(runtime)
            command = ("/usr/bin/python3", "-m", "borg", *arguments[1:])
        self.commands.append(arguments)
        return await self.real.run(command, cwd=cwd, environment=child_environment, pass_fds=pass_fds)


def test_real_borg_archive_verification_and_isolated_restore(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        engine = create_async_engine(postgres_url, hide_parameters=True)
        schema = "backup_" + uuid4().hex
        target_name = "restore_" + uuid4().hex
        target_engine = create_async_engine(make_url(postgres_url).set(database=target_name), hide_parameters=True)
        repository = PostgresRepository(engine, schema)
        executor = RealBorgExecutor(tmp_path / "unused", pg_binary())
        backup = manager(tmp_path, executor)
        configure_database(backup, postgres_url, schema)
        backup.repository = repository
        try:
            await repository.initialize()
            await repository.commit_page(page(event()))
            lease = await repository.claim_job("worker", 120)
            assert lease is not None
            artifacts = backup.artifacts
            assert artifacts is not None
            digest = artifacts.put(b"real borg artifact")
            await repository.save_checkpoint(lease, "capture", digest)
            primary = Path(backup.config.storage.data_root)
            broker = primary / "broker-sessions"
            broker.mkdir()
            identity = "a" * 64
            (broker / (identity + ".result.json")).write_bytes(b'{"text":"completed"}')
            (broker / (identity + ".session.json")).write_bytes(b'{"session":"pending-cleanup"}')
            (broker / (identity + ".lock")).write_bytes(b"original lock contents")
            (broker / (identity + ".result.json.fixture.tmp")).write_bytes(b"incomplete")
            quota = primary / "quotas" / "requests.db"
            quota.parent.mkdir()
            await backup.initialize_repository()
            with closing(sqlite3.connect(quota)) as live_quota:
                live_quota.execute("PRAGMA journal_mode=WAL")
                live_quota.execute("CREATE TABLE quota(uses INTEGER)")
                live_quota.execute("INSERT INTO quota VALUES (8)")
                live_quota.commit()
                live_quota.execute("UPDATE quota SET uses=9")
                result = await backup.backup_now()
                live_quota.rollback()
            assert await backup.archives() == (result.archive,)
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await connection.execute(text(f"CREATE DATABASE {target_name}"))
            async with target_engine.begin() as connection:
                await connection.execute(text("CREATE EXTENSION vector"))
            target_database = backup.config.database.model_copy(update={"name": target_name, "credential_ref": "fresh-target"})
            target_provider = create_autospec(CredentialProvider, instance=True)
            target_provider.resolve.return_value = SecretBundle(
                fields={"password": SecretStr("isolated-database-fixture")}, provider_revision="restore-fixture"
            )
            primary = Path(backup.config.storage.data_root)
            primary.rename(tmp_path / "removed-primary")
            cast(Mock, backup.storage_checker.check).side_effect = StorageError("Primary missing")
            backup.repository = None
            backup.artifacts = None
            restored = await backup.restore(result.archive, tmp_path / "restore-real", target_database, isolated=True,
                                            target_credentials=cast(CredentialProvider, target_provider))
            with closing(sqlite3.connect((restored.target / "quotas" / "requests.db").as_uri() + "?mode=ro", uri=True)) as quota_copy:
                assert quota_copy.execute("SELECT uses FROM quota").fetchall() == [(8,)]
            inventory = json.loads((restored.target / "manifest.json").read_bytes())["files"]
            expected_members = {"quotas/requests.db", "broker-sessions/" + identity + ".result.json",
                                "broker-sessions/" + identity + ".session.json"}
            assert {key for key in inventory if key.startswith(("quotas/", "broker-sessions/"))} == expected_members
            restored_broker = restored.target / "broker-sessions"
            assert (restored_broker / (identity + ".result.json")).read_bytes() == b'{"text":"completed"}'
            assert (restored_broker / (identity + ".session.json")).read_bytes() == b'{"session":"pending-cleanup"}'
            assert (restored_broker / (identity + ".lock")).read_bytes() == b""
            assert not restored.recovery_ready
            assert not primary.exists()
            assert target_provider.resolve.call_count == 2
            target_provider.resolve.assert_called_with("fresh-target")
            assert (restored.target / ".paused").is_file()
            assert (restored.target / "artifacts" / digest[:2] / digest).read_bytes() == b"real borg artifact"
            assert [command[1] for command in executor.commands if command[0] == "borg"] == [
                "init", "create", "check", "extract", "prune", "compact", "list", "check", "extract"]
        finally:
            await target_engine.dispose()
            async with engine.connect() as connection:
                connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await connection.execute(text(f"DROP DATABASE IF EXISTS {target_name} WITH (FORCE)"))
                await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await engine.dispose()
    asyncio.run(run())
