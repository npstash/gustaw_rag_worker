"""Check disk identities before persistent writes."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Protocol

from gustaw_rag_worker.config import StorageConfig, reject_placeholder

MARKER_NAME: str = ".gustaw-rag-worker-storage"


class StorageError(RuntimeError):
    pass


@dataclass(frozen=True)
class MountIdentity:
    root: Path
    device: int
    physical_device: str
    uuid: str


class StorageProbe(Protocol):
    def inspect(self, root: Path, uuid: str, marker: str, minimum_free_bytes: int) -> MountIdentity: ...


class LinuxStorageProbe:
    def __init__(self, uuid_directory: Path | None = None) -> None:
        self.uuid_directory: Path = uuid_directory or (Path("/run/host-disk-uuids") if Path("/run/host-disk-uuids").is_dir() else Path("/dev/disk/by-uuid"))

    def inspect(self, root: Path, uuid: str, marker: str, minimum_free_bytes: int) -> MountIdentity:
        try:
            reject_placeholder(uuid)
            reject_placeholder(marker)
            if re.fullmatch(r"[A-Za-z0-9-]+", uuid) is None:
                raise StorageError("Invalid filesystem UUID")
            if not root.is_absolute() or root.resolve(strict=True) != root:
                raise StorageError("Storage root must be an existing direct path")
            metadata = root.stat()
            if not stat.S_ISDIR(metadata.st_mode):
                raise StorageError("Storage root is not a directory")
            marker_path = root / MARKER_NAME
            descriptor = os.open(marker_path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or stream.read(4097).rstrip("\n") != marker:
                    raise StorageError("Storage marker does not match")
            device_path = self.uuid_directory / uuid
            if not device_path.is_symlink():
                raise StorageError("Filesystem UUID link is missing")
            device_name = Path(os.readlink(device_path)).name
            number = f"{os.major(metadata.st_dev)}:{os.minor(metadata.st_dev)}"
            mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
            mounted = False
            for line in mounts:
                fields = line.split()
                if len(fields) > 5 and fields[2] == number:
                    mount = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4]))
                    separator = fields.index("-")
                    source = fields[separator + 2]
                    if (root == mount or mount in root.parents) and Path(source).name == device_name:
                        mounted = True
            if not mounted:
                raise StorageError("Storage filesystem is not mounted")
            physical = (Path("/sys/dev/block") / number).resolve(strict=True)
            if (physical / "partition").exists():
                physical = physical.parent
            if not (physical / "device").exists():
                raise StorageError("Physical storage identity cannot be verified")
            if shutil.disk_usage(root).free < minimum_free_bytes:
                raise StorageError("Storage has insufficient free space")
            return MountIdentity(root, metadata.st_dev, str(physical), uuid)
        except StorageError:
            raise
        except (OSError, ValueError, UnicodeError, IndexError):
            raise StorageError("Storage identity cannot be verified") from None


class StorageChecker:
    def __init__(self, config: StorageConfig, probe: StorageProbe | None = None) -> None:
        self.config: StorageConfig = config
        self.probe: StorageProbe = probe or LinuxStorageProbe()

    def check(self, require_backup: bool = False) -> tuple[MountIdentity, ...]:
        primary = self.probe.inspect(Path(self.config.data_root), self.config.primary_uuid,
                                     self.config.primary_marker, self.config.minimum_free_bytes)
        if not require_backup:
            return (primary,)
        backup = self.check_backup()
        if primary.uuid == backup.uuid or primary.device == backup.device or primary.physical_device == backup.physical_device:
            raise StorageError("Primary and backup storage must use different physical disks")
        return primary, backup


    def check_backup(self) -> MountIdentity:
        return self.probe.inspect(Path(self.config.backup_root), self.config.backup_uuid,
                                  self.config.backup_marker, self.config.minimum_free_bytes)
