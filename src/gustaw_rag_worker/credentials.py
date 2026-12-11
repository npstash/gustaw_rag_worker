"""Give the secrets of the configuration by their names, from the credential store of maya-auth."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from maya_auth import CredentialStore, CredentialStoreError

from gustaw_rag_worker.config import CredentialsConfig, SecretConfig


@dataclass(frozen=True)
class SecretSelection:
    """The secrets `names` of one credentials section."""

    credentials: CredentialsConfig
    names: tuple[str, ...]


def secret_ref(*, credentials: CredentialsConfig, name: str) -> SecretConfig:
    """The place of the secret `name`. Raise CredentialStoreError if the configuration does not name it."""
    ref = credentials.secrets.get(name)
    if ref is None:
        raise CredentialStoreError("the configuration names no secret " + repr(name))
    return ref


def preload(*, store: CredentialStore, selections: Sequence[SecretSelection]) -> None:
    """Read each secret of `selections` into `store` in the one preload of the process.

    A missing secret raises SecretNotFoundError, and the store keeps no value.
    """
    with store.preload() as block:
        for selection in selections:
            for name in selection.names:
                ref = secret_ref(credentials=selection.credentials, name=name)
                block.read(vault=selection.credentials.vault, system=ref.system, key=ref.key, env=ref.env)


@dataclass(frozen=True)
class Secrets:
    """The secrets of one credentials section, from the credential store of the process."""

    store: CredentialStore
    credentials: CredentialsConfig

    def get_secret(self, name: str) -> str:
        """The value of the secret `name`. A missing secret raises CredentialStoreError."""
        ref = secret_ref(credentials=self.credentials, name=name)
        return self.store.get_secret(vault=self.credentials.vault, system=ref.system, key=ref.key)
