"""Create verified Borg archives and restore into isolated empty targets."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import asyncio
import hashlib
import fcntl
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import stat
import sqlite3
import time
import shutil
from tempfile import TemporaryDirectory
from typing import Protocol, cast
from uuid import uuid4

from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import create_async_engine

from gustaw_rag_worker.artifacts import FileArtifactStore
from gustaw_rag_worker.config import AppConfig, DatabaseConfig
from gustaw_rag_worker.credentials import CredentialProvider
from gustaw_rag_worker.repository import PostgresRepository
from gustaw_rag_worker.storage import StorageChecker


COMMAND_TIMEOUT_SECONDS: int = 3600
COMMAND_OUTPUT_MAX_BYTES: int = 1048576
COPY_BLOCK_BYTES: int = 1048576


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes = b""


class CommandExecutor(Protocol):
    async def run(self, arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
                  pass_fds: tuple[int, ...] = ()) -> CommandResult: ...


class SubprocessExecutor:
    async def run(self, arguments: tuple[str, ...], *, cwd: Path, environment: Mapping[str, str],
                  pass_fds: tuple[int, ...] = ()) -> CommandResult:
        try:
            process = await asyncio.create_subprocess_exec(*arguments, cwd=cwd, env=dict(environment),
                                                          pass_fds=pass_fds, stdin=asyncio.subprocess.DEVNULL,
                                                          stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(COMMAND_TIMEOUT_SECONDS):
                    if process.stdout is None:
                        raise BackupError("Backup command output is unavailable")
                    output = bytearray()
                    while block := await process.stdout.read(65536):
                        output.extend(block)
                        if len(output) > COMMAND_OUTPUT_MAX_BYTES:
                            raise BackupError("Backup command output exceeds its limit")
                    await process.wait()
                return CommandResult(process.returncode if process.returncode is not None else -1, bytes(output))
            except BaseException as error:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                if isinstance(error, TimeoutError):
                    raise BackupError("Backup command exceeded its time limit") from None
                raise
        except OSError:
            raise BackupError("Required backup executable is unavailable") from None


@dataclass(frozen=True)
class BackupResult:
    archive: str
    manifest_hash: str
    completed_at: str
    recovery_point_at: str = ""
    credential_recovery_ready: bool = False


@dataclass(frozen=True)
class RestoreResult:
    archive: str
    target: Path
    imports_paused: bool = True
    tokens_revoked: bool = True
    recovery_ready: bool = False


class BackupService(Protocol):
    async def backup_now(self) -> BackupResult: ...
    async def backup_if_due(self) -> BackupResult | None: ...
    def status(self, now: datetime | None = None) -> dict[str, object]: ...
    async def initialize_repository(self) -> None: ...
    async def restore(self, archive: str, target: Path, target_database: DatabaseConfig, *,
                      isolated: bool = False, target_credentials: CredentialProvider | None = None) -> RestoreResult: ...


def _write(path: Path, content: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _json(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _hash(path: Path) -> str:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise BackupError("Snapshot member is not a regular file")
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _under(path: Path, root: Path) -> None:
    if not path.is_absolute() or path.resolve() != path or not path.is_relative_to(root):
        raise BackupError("Backup path is outside its configured storage")


def _verify_artifact(root: Path, digest: str) -> Path:
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise BackupError("Invalid artifact digest")
    path = root / digest[:2] / digest
    _under(path, root)
    if _hash(path) != digest:
        raise BackupError("Artifact hash does not match")
    return path


def _copy_artifact(root: Path, digest: str, destination: Path) -> None:
    source = _verify_artifact(root, digest)
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    output = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    copied = hashlib.sha256()
    with os.fdopen(descriptor, "rb") as reader, os.fdopen(output, "wb") as writer:
        while block := reader.read(COPY_BLOCK_BYTES):
            writer.write(block)
            copied.update(block)
        writer.flush()
        os.fsync(writer.fileno())
    if copied.hexdigest() != digest:
        raise BackupError("Artifact changed during backup")
    descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _snapshot_quota(data_root: Path, stage: Path) -> None:
    source = data_root / "quotas" / "requests.db"
    _under(source, data_root)
    try:
        metadata = source.stat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(metadata.st_mode):
        raise BackupError("Quota database must be a regular file")
    target = stage / "quotas" / "requests.db"
    target.parent.mkdir(mode=0o700)
    _write(target, b"")
    deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS

    def check_deadline(status: int, remaining: int, total: int) -> None:
        if time.monotonic() >= deadline:
            raise BackupError("Quota snapshot exceeded its time limit")

    try:
        with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as reader,
              closing(sqlite3.connect(target)) as writer):
            reader.backup(writer, pages=256, progress=check_deadline)
            writer.execute("PRAGMA journal_mode=DELETE").fetchone()
    except sqlite3.Error:
        raise BackupError("Quota database snapshot failed") from None


_BROKER_MEMBER: re.Pattern[str] = re.compile(r"([0-9a-f]{64})\.(?:result|session)\.json")


def _broker_identities(directory: Path) -> set[str]:
    return {match.group(1) for entry in directory.iterdir()
            if (match := _BROKER_MEMBER.fullmatch(entry.name)) is not None}


async def _snapshot_broker(data_root: Path, stage: Path) -> None:
    source = data_root / "broker-sessions"
    _under(source, data_root)
    try:
        identities = _broker_identities(source)
    except FileNotFoundError:
        return
    for identity in sorted(identities):
        lock = os.open(source / (identity + ".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(lock).st_mode):
                raise BackupError("Broker lock must be a regular file")
            async with asyncio.timeout(COMMAND_TIMEOUT_SECONDS):
                while True:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        await asyncio.sleep(0.1)
            for suffix in (".session.json", ".result.json"):
                name = identity + suffix
                try:
                    descriptor = os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                except FileNotFoundError:
                    continue
                with os.fdopen(descriptor, "rb") as reader:
                    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                        raise BackupError("Broker checkpoint must be a regular file")
                    output = stage / "broker-sessions"
                    output.mkdir(mode=0o700, exist_ok=True)
                    _write(output / name, reader.read())
        finally:
            os.close(lock)


class BackupManager:
    def __init__(self, config: AppConfig, credentials: CredentialProvider, repository: PostgresRepository | None,
                 artifacts: FileArtifactStore | None, *, executor: CommandExecutor | None = None,
                 storage_checker: StorageChecker | None = None) -> None:
        self.config: AppConfig = config
        self.credentials: CredentialProvider = credentials
        self.repository: PostgresRepository | None = repository
        self.artifacts: FileArtifactStore | None = artifacts
        self.executor: CommandExecutor = executor or SubprocessExecutor()
        self.storage_checker: StorageChecker = storage_checker or StorageChecker(config.storage)
        self.staging_root: Path = Path(config.backup.staging_root)

    def _preflight(self) -> None:
        self.config.validate_production(role="backup")
        identities = self.storage_checker.check()
        if not self.staging_root.is_absolute() or self.staging_root.resolve() != self.staging_root:
            raise BackupError("Backup staging path must be direct and absolute")
        ancestor = self.staging_root
        while not ancestor.exists():
            ancestor = ancestor.parent
        if ancestor.stat().st_dev != identities[0].device:
            raise BackupError("Backup staging must use the verified primary filesystem")
        self._check_archive_configuration()
        if self.artifacts is not None:
            _under(self.artifacts.root, Path(self.config.storage.data_root))
        self.staging_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.staging_root.chmod(0o700)
        try:
            self.storage_checker.check(require_backup=True)
        except Exception:
            self._status("failed")
            raise

    def _check_archive_configuration(self) -> None:
        _under(Path(self.config.backup.repository), Path(self.config.storage.backup_root))
        if re.fullmatch(r"gustaw_rag_worker-[A-Za-z0-9_-]*", self.config.backup.archive_prefix) is None:
            raise BackupError("Archive prefix must identify this project")

    def _environment(self, working_root: Path | None = None) -> dict[str, str]:
        # Pass only public process settings to child processes.
        root = working_root if working_root is not None else self.staging_root
        return {"PATH": os.defpath, "LANG": "C.UTF-8",
                "BORG_CACHE_DIR": str(root / "borg-cache"),
                "BORG_CONFIG_DIR": str(root / "borg-config"),
                "BORG_SECURITY_DIR": str(root / "borg-security"),
                "TMPDIR": str(root)}

    async def _borg(self, arguments: tuple[str, ...], cwd: Path, *, working_root: Path | None = None) -> bytes:
        passphrase = self.credentials.resolve(self.config.backup.credential_ref).get("passphrase")
        if "\n" in passphrase or "\x00" in passphrase:
            raise BackupError("Borg credential has an invalid format")
        descriptor = os.memfd_create("borg-passphrase", flags=os.MFD_CLOEXEC)
        try:
            os.fchmod(descriptor, 0o600)
            os.write(descriptor, passphrase.encode())
            os.lseek(descriptor, 0, os.SEEK_SET)
            environment = self._environment(working_root)
            environment["BORG_PASSPHRASE_FD"] = str(descriptor)
            result = await self.executor.run(("borg", *arguments), cwd=cwd, environment=environment, pass_fds=(descriptor,))
            if result.returncode != 0:
                raise BackupError("Borg operation failed; retention was not authorized")
            return result.stdout
        finally:
            os.close(descriptor)

    @contextmanager
    def _postgres_environment(self, database: DatabaseConfig, *, restore: bool = False,
                              target_credentials: CredentialProvider | None = None,
                              working_root: Path | None = None) -> Iterator[tuple[dict[str, str], int]]:
        credentials = target_credentials if target_credentials is not None else self.credentials
        password = credentials.resolve(database.credential_ref if restore else database.backup_credential_ref).get("password")
        user = database.app_user if restore else database.backup_user
        values = (database.host, str(database.port), database.name, user, password)
        if any("\n" in value or "\r" in value or "\x00" in value for value in values):
            raise BackupError("Database credential has an invalid format")
        descriptor = os.memfd_create("postgres-pgpass", flags=os.MFD_CLOEXEC)
        try:
            os.fchmod(descriptor, 0o600)
            content = ":".join(value.replace("\\", "\\\\").replace(":", "\\:") for value in values) + "\n"
            os.write(descriptor, content.encode())
            os.lseek(descriptor, 0, os.SEEK_SET)
            environment = self._environment(working_root)
            environment["PGPASSFILE"] = f"/proc/self/fd/{descriptor}"
            yield environment, descriptor
        finally:
            os.close(descriptor)

    async def _postgres(self, executable: str, database: DatabaseConfig, arguments: tuple[str, ...],
                        cwd: Path, *, restore: bool = False,
                        target_credentials: CredentialProvider | None = None) -> None:
        user = database.app_user if restore else database.backup_user
        with self._postgres_environment(database, restore=restore, target_credentials=target_credentials,
                                        working_root=cwd if restore else None) as (environment, descriptor):
            result = await self.executor.run((executable, "--host", database.host, "--port", str(database.port),
                                              "--username", user, "--dbname", database.name, "--no-password", *arguments),
                                             cwd=cwd, environment=environment, pass_fds=(descriptor,))
            if result.returncode != 0:
                raise BackupError("Database backup or restore failed")

    def _status(self, state: str, *, archive: str | None = None, recovery_point_at: str | None = None) -> None:
        path = self.staging_root / "status.json"
        previous: object = {}
        if path.exists():
            try:
                previous = json.loads(path.read_bytes())
            except (ValueError, OSError):
                previous = {}
        payload: dict[str, object] = dict(cast(dict[str, object], previous)) if isinstance(previous, dict) else {}
        now = datetime.now(timezone.utc).isoformat()
        payload.update({"state": state, "credential_recovery_ready": False})
        if state == "running" or "last_attempt_at" not in payload:
            payload["last_attempt_at"] = now
        if state == "failed":
            payload["last_failure_at"] = now
        if archive is not None:
            payload["last_attempt_archive"] = archive
        if state == "verified":
            payload["archive"] = archive
            payload["last_success_at"] = now
            payload["last_check_at"] = now
            payload["recovery_point_at"] = recovery_point_at
        temporary = self.staging_root / (".status-" + uuid4().hex)
        _write(temporary, _json(payload))
        temporary.replace(path)

    def status(self, now: datetime | None = None) -> dict[str, object]:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            raise BackupError("Backup status requires an aware timestamp")
        raw: object = {}
        path = self.staging_root / "status.json"
        try:
            if path.stat().st_size > COMMAND_OUTPUT_MAX_BYTES:
                raise BackupError("Backup status exceeds its limit")
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                raw = json.load(stream)
        except (OSError, ValueError):
            raw = {}
        allowed = {"state", "archive", "last_attempt_archive", "last_attempt_at", "last_failure_at", "last_success_at", "last_check_at", "recovery_point_at"}
        payload: dict[str, object] = {key: value for key, value in cast(dict[str, object], raw).items() if key in allowed and isinstance(value, str)} if isinstance(raw, dict) else {}
        age: float | None = None
        recovery_point = payload.get("recovery_point_at")
        if isinstance(recovery_point, str):
            try:
                recovered_at = datetime.fromisoformat(recovery_point)
                if recovered_at.tzinfo is not None:
                    age = (current - recovered_at).total_seconds()
            except ValueError:
                pass
        payload.update({"backup_age_seconds": age, "backup_due": age is None or age < 0 or age >= self.config.backup.interval_seconds,
                        "credential_recovery_ready": False})
        return payload

    async def backup_if_due(self) -> BackupResult | None:
        if self.status()["backup_due"] is not True:
            return None
        return await self.backup_now()

    async def initialize_repository(self) -> None:
        """Initialize a new dedicated repository through an explicit local action."""
        self._preflight()
        repository = Path(self.config.backup.repository)
        if repository.exists() and any(repository.iterdir()):
            raise BackupError("Repository initialization requires an empty target")
        repository.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        await self._borg(("init", "--encryption", self.config.backup.encryption, str(repository)), self.staging_root)

    async def archives(self) -> tuple[str, ...]:
        self._preflight()
        data: object = json.loads(await self._borg(("list", "--json", self.config.backup.repository), self.staging_root))
        if not isinstance(data, dict) or not isinstance(data.get("archives"), list):
            raise BackupError("Invalid Borg archive list")
        output: list[str] = []
        for item in data["archives"]:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                name = cast(str, item["name"])
                if name.startswith(self.config.backup.archive_prefix):
                    output.append(name)
        return tuple(output)

    async def backup_now(self) -> BackupResult:
        self._preflight()
        descriptor = os.open(self.staging_root / ".coordinator.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupError("Another backup operation is active") from None
            return await self._backup_now()
        finally:
            os.close(descriptor)

    async def _backup_now(self) -> BackupResult:
        repository = self.repository
        artifacts = self.artifacts
        if repository is None or artifacts is None:
            raise BackupError("Backup creation requires a database repository and artifact store")
        self._status("running")
        archive = self.config.backup.archive_prefix + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex
        stage = self.staging_root / archive
        stage.mkdir(mode=0o700)
        try:
            recovery_point_at = datetime.now(timezone.utc).isoformat()
            async with repository.backup_snapshot() as snapshot:
                artifact_root = stage / "artifacts"
                artifact_root.mkdir(mode=0o700)
                for digest in snapshot.artifact_hashes:
                    destination = artifact_root / digest[:2] / digest
                    destination.parent.mkdir(mode=0o700, exist_ok=True)
                    _copy_artifact(artifacts.root, digest, destination)
                await self._postgres("pg_dump", self.config.database,
                                     ("--format=custom", "--no-owner", "--no-privileges", "--schema", repository.schema,
                                      "--snapshot", snapshot.snapshot_id, "--file", str(stage / "database.dump")), stage)
                dump_descriptor = os.open(stage / "database.dump", os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    os.fsync(dump_descriptor)
                finally:
                    os.close(dump_descriptor)
                # Immutable artifacts have no delete API. The durable stage retains each snapshot pin.
                _write(stage / "config.json", self.config.model_dump_json().encode())
                _write(stage / "release.json", _json({"deployment": self.config.deployment.model_dump(mode="json"),
                                                       "application_version": version("gustaw-rag-worker"),
                                                       "schema": repository.schema, "schema_version": self.config.schema_version,
                                                       "roles": [self.config.database.app_user, self.config.database.backup_user]}))
                _write(stage / "recovery.json", _json({"credential_recovery_ready": False,
                                                        "required_operator_action": "Verify separate credential recovery coverage before release"}))
            data_root = Path(self.config.storage.data_root)
            try:
                _snapshot_quota(data_root, stage)
                await _snapshot_broker(data_root, stage)
            except (OSError, TimeoutError):
                raise BackupError("Auxiliary state snapshot failed") from None
            members = {str(path.relative_to(stage)): _hash(path) for path in stage.rglob("*") if path.is_file()}
            manifest = {"format": 1, "archive": archive, "index_generation": snapshot.index_generation,
                        "artifact_hashes": list(snapshot.artifact_hashes), "files": members,
                        "created_at": recovery_point_at, "schema": repository.schema}
            _write(stage / "manifest.json", _json(manifest))
            manifest_hash = _hash(stage / "manifest.json")
            self.verify_stage(stage)
            await self._borg(("create", "--compression", "lz4", self.config.backup.repository + "::" + archive, "."), stage)
            await self._borg(("check", "--verify-data", self.config.backup.repository + "::" + archive), stage)
            # Verify extracted bytes before retention can remove an older archive.
            verification = self.staging_root / (".verify-" + uuid4().hex)
            verification.mkdir(mode=0o700)
            await self._borg(("extract", self.config.backup.repository + "::" + archive), verification)
            self.verify_stage(verification)
            if _hash(verification / "manifest.json") != manifest_hash:
                raise BackupError("Archived manifest does not match the snapshot")
            await self._borg(("prune", "--glob-archives", self.config.backup.archive_prefix + "*",
                              "--keep-daily", str(self.config.backup.keep_daily), "--keep-weekly", str(self.config.backup.keep_weekly),
                              "--keep-monthly", str(self.config.backup.keep_monthly), self.config.backup.repository), stage)
            await self._borg(("compact", self.config.backup.repository), stage)
            self._status("verified", archive=archive, recovery_point_at=recovery_point_at)
            shutil.rmtree(stage)
            shutil.rmtree(verification)
            return BackupResult(archive, manifest_hash, datetime.now(timezone.utc).isoformat(), recovery_point_at)
        except BaseException:
            self._status("failed", archive=archive)
            raise

    @staticmethod
    def verify_stage(stage: Path) -> dict[str, object]:
        try:
            payload: object = json.loads((stage / "manifest.json").read_bytes())
            if not isinstance(payload, dict) or payload.get("format") != 1:
                raise BackupError("Invalid snapshot manifest")
            manifest = cast(dict[str, object], payload)
            files = manifest.get("files")
            if not isinstance(files, dict) or not {"database.dump", "config.json", "release.json", "recovery.json"}.issubset(files):
                raise BackupError("Incomplete snapshot manifest")
            actual: set[str] = set()
            for path in stage.rglob("*"):
                if path.is_symlink():
                    raise BackupError("Snapshot contains a symbolic link")
                if path.is_file() and path != stage / "manifest.json":
                    actual.add(str(path.relative_to(stage)))
            if actual != set(files):
                raise BackupError("Snapshot inventory does not match")
            for name, digest in files.items():
                if not isinstance(name, str) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise BackupError("Invalid snapshot member")
                member = stage / name
                _under(member, stage)
                if _hash(member) != digest:
                    raise BackupError("Snapshot hash does not match")
            hashes = manifest.get("artifact_hashes")
            if not isinstance(hashes, list) or any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in hashes):
                raise BackupError("Invalid artifact inventory")
            for digest in hashes:
                if _hash(stage / "artifacts" / digest[:2] / digest) != digest:
                    raise BackupError("Artifact hash does not match")
            return manifest
        except BackupError:
            raise
        except (OSError, ValueError, TypeError):
            raise BackupError("Snapshot verification failed") from None

    async def restore(self, archive: str, target: Path, target_database: DatabaseConfig, *,
                      isolated: bool = False, target_credentials: CredentialProvider | None = None) -> RestoreResult:
        if not isolated:
            raise BackupError("Restore requires an explicit isolated target")
        if not archive.startswith(self.config.backup.archive_prefix) or re.fullmatch(r"[A-Za-z0-9_-]+", archive) is None:
            raise BackupError("Archive does not belong to this project")
        if not target.is_absolute() or target.resolve() != target:
            raise BackupError("Restore target must be an absolute direct path")
        production_roots: tuple[Path, ...] = (Path(self.config.storage.data_root), Path(self.config.storage.backup_root))
        if self.artifacts is not None:
            production_roots += (self.artifacts.root,)
        if any(target.is_relative_to(root) or root.is_relative_to(target) for root in production_roots):
            raise BackupError("Restore target must be separate from production storage")
        production = self.config.database
        if (target_database.host, target_database.port, target_database.name) == (production.host, production.port, production.name):
            raise BackupError("Restore database must be separate from production")
        if target.exists() and any(target.iterdir()):
            raise BackupError("Restore target must be empty")
        self.config.validate_production(role="backup")
        self._check_archive_configuration()
        self.storage_checker.check_backup()
        credentials = target_credentials if target_credentials is not None else self.credentials
        password = credentials.resolve(target_database.credential_ref).get("password")
        url = URL.create("postgresql+asyncpg", username=target_database.app_user, password=password,
                         host=target_database.host, port=target_database.port, database=target_database.name)
        engine = create_async_engine(url, hide_parameters=True)
        try:
            async with engine.begin() as connection:
                tables = await connection.execute(text("SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema')"))
                if tables.scalar_one() != 0:
                    raise BackupError("Restore database must have no user tables")
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".restore-runtime-", dir=target) as runtime:
                archive_ref = self.config.backup.repository + "::" + archive
                await self._borg(("check", "--verify-data", archive_ref), target, working_root=Path(runtime))
                await self._borg(("extract", archive_ref), target, working_root=Path(runtime))
            manifest = self.verify_stage(target)
            if manifest.get("archive") != archive or manifest.get("schema") != target_database.schema_name:
                raise BackupError("Restore manifest does not match the target")
            _write(target / ".paused", b"")
            broker_root = target / "broker-sessions"
            if broker_root.is_dir():
                for identity in _broker_identities(broker_root):
                    _write(broker_root / (identity + ".lock"), b"")
            await self._postgres("pg_restore", target_database,
                                 ("--exit-on-error", "--single-transaction", "--no-owner", "--no-privileges", str(target / "database.dump")),
                                 target, restore=True, target_credentials=credentials)
            restored_repository = PostgresRepository(engine, target_database.schema_name)
            restored_artifacts = FileArtifactStore(target / "artifacts")
            async with restored_repository.backup_snapshot() as snapshot:
                if set(snapshot.artifact_hashes) != set(cast(list[str], manifest["artifact_hashes"])):
                    raise BackupError("Database artifact references do not match the snapshot")
                for digest in snapshot.artifact_hashes:
                    _verify_artifact(restored_artifacts.root, digest)
            schema = target_database.schema_name
            async with engine.begin() as connection:
                await connection.execute(text(f"UPDATE {schema}.principals SET enabled=false"))
                await connection.execute(text(f"UPDATE {schema}.jobs SET state='pending',owner=NULL,expires_at=NULL,fence=fence+1 WHERE state IN ('leased','pending','retry_wait')"))
                await connection.execute(text(f"UPDATE {schema}.sources SET status='blocked_auth'"))
                await connection.execute(text(f"UPDATE {schema}.accounts SET status='blocked'"))
                await connection.execute(text(f"UPDATE {schema}.index_state SET generation=generation+1"))
            _write(target / "RESTORE_REQUIRES_RELEASE_CHECKS.json", _json({"imports_paused": True, "tokens_revoked": True,
                                                                           "credential_recovery_ready": False,
                                                                           "source_reconciliation_required": True}))
            return RestoreResult(archive, target)
        finally:
            await engine.dispose()
