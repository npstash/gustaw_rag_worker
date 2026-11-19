"""Resolve declared credential fields without provider fallback."""
from __future__ import annotations

import importlib
import hashlib
import hmac
import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol, cast

from pydantic import SecretStr

from gustaw_rag_worker.config import CredentialReference, CredentialsConfig, reject_placeholder


class CredentialError(RuntimeError):
    def __init__(self, code: Literal["missing", "locked", "expired", "invalid"]) -> None:
        self.code: str = code
        super().__init__(f"Credential resolution failed: {code}")


@dataclass(frozen=True)
class SecretBundle:
    fields: Mapping[str, SecretStr] = field(repr=False)
    provider_revision: str
    expires_at: datetime | None = None

    def get(self, name: str) -> str:
        if self.expires_at is not None and self.expires_at <= datetime.now(timezone.utc):
            raise CredentialError("expired")
        value = self.fields.get(name)
        if value is None:
            raise CredentialError("missing")
        return value.get_secret_value()


class CredentialProvider(Protocol):
    def resolve(self, reference: str) -> SecretBundle: ...


class VaultCredential(Protocol):
    def secrets(self) -> Mapping[str, str]: ...


class VaultLoader(Protocol):
    def __call__(self, system: str, vault_home: Path) -> Mapping[str, str]: ...


class VaultGetCredential(Protocol):
    def __call__(self, system: str, vault_home: Path) -> object: ...


def _bundle(raw: Mapping[str, str], reference: CredentialReference, revision: str) -> SecretBundle:
    if set(raw) != set(reference.fields):
        raise CredentialError("invalid")
    validated: dict[str, SecretStr] = {}
    for key, value in raw.items():
        try:
            reject_placeholder(value)
        except ValueError:
            raise CredentialError("invalid") from None
        validated[key] = SecretStr(value)
    return SecretBundle(fields=validated, provider_revision=revision)


class ConfigCredentialProvider:
    def __init__(self, path: Path, references: Mapping[str, CredentialReference]) -> None:
        self._path: Path = path
        self._references: Mapping[str, CredentialReference] = references

    def resolve(self, reference: str) -> SecretBundle:
        specification = self._references.get(reference)
        if specification is None:
            raise CredentialError("missing")
        try:
            descriptor = os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                    raise CredentialError("invalid")
                if metadata.st_uid != os.geteuid():
                    raise CredentialError("invalid")
                payload: object = json.load(stream)
        except FileNotFoundError:
            raise CredentialError("missing") from None
        except (PermissionError, OSError):
            raise CredentialError("locked") from None
        except (ValueError, UnicodeError):
            raise CredentialError("invalid") from None
        if not isinstance(payload, dict) or payload.get("example_only") is True:
            raise CredentialError("invalid")
        mapping = cast(dict[str, object], payload)
        if not set(mapping).issubset(set(self._references) | {"example_only"}):
            raise CredentialError("invalid")
        item = mapping.get(reference)
        if item is None:
            raise CredentialError("missing")
        if not isinstance(item, dict):
            raise CredentialError("invalid")
        raw: dict[str, str] = {}
        for key, value in item.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CredentialError("invalid")
            raw[key] = value
        return _bundle(raw, specification, f"config:{metadata.st_mtime_ns}:{metadata.st_size}")


def _load_vault(system: str, vault_home: Path) -> Mapping[str, str]:
    try:
        module = importlib.import_module("credstore")
        function = cast(VaultGetCredential, getattr(module, "get_credential"))
        credential = function(system=system, vault_home=vault_home)
        secrets_method = getattr(credential, "secrets", None)
        if not callable(secrets_method):
            raise CredentialError("invalid")
        values: object = secrets_method()
        if not isinstance(values, Mapping):
            raise CredentialError("invalid")
        output: dict[str, str] = {}
        for key, value in values.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise CredentialError("invalid")
            output[key] = value
        return output
    except CredentialError:
        raise
    except Exception:
        raise CredentialError("locked") from None


class VaultCredentialProvider:
    def __init__(self, vault_home: Path, references: Mapping[str, CredentialReference], loader: VaultLoader = _load_vault) -> None:
        self._vault_home: Path = vault_home
        self._references: Mapping[str, CredentialReference] = references
        self._loader: VaultLoader = loader
        self._revision_key: bytes = os.urandom(32)

    def resolve(self, reference: str) -> SecretBundle:
        specification = self._references.get(reference)
        if specification is None:
            raise CredentialError("missing")
        try:
            reject_placeholder(specification.system)
            values = self._loader(specification.system, self._vault_home)
            encoded = json.dumps(dict(values), sort_keys=True, separators=(",", ":")).encode()
            revision = hmac.new(self._revision_key, encoded, hashlib.sha256).hexdigest()
            return _bundle(values, specification, f"vault:process:{revision}")
        except CredentialError:
            raise
        except ValueError:
            raise CredentialError("invalid") from None
        except Exception:
            raise CredentialError("locked") from None


def credential_provider(config: CredentialsConfig) -> CredentialProvider:
    if config.provider == "config":
        return ConfigCredentialProvider(Path(config.config_file), config.references)
    return VaultCredentialProvider(Path(config.vault_home), config.references)
