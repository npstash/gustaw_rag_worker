"""Check Google consent boundaries with controlled HTTP responses."""
from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from gustaw_rag_worker.config import load_config
from gustaw_rag_worker.credentials import SecretBundle
from gustaw_rag_worker.provisioning import GoogleConsentSession, ProvisioningError, complete_google_consent

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"


class Provider:
    def resolve(self, reference: str) -> SecretBundle:
        return SecretBundle({"client_id": SecretStr("fixture-client"), "client_secret": SecretStr("fixture-secret")}, "fixture")


class Administrator:
    def __init__(self) -> None:
        self.writes: list[tuple[str, dict[str, str]]] = []

    def write(self, reference: str, values: Mapping[str, str], *, create_only: bool = False) -> None:
        self.writes.append((reference, dict(values)))


def test_google_pkce_state_identity_and_read_only_scopes() -> None:
    config = load_config(EXAMPLE, production=False).sources.google
    account = config.accounts[0].model_copy(update={"email": "person@example.org", "gmail_enabled": True, "docs_enabled": False})
    config = config.model_copy(update={"oauth_authorize_url": "https://accounts.example.org/auth", "oauth_token_url": "https://accounts.example.org/token", "gmail_base_url": "https://gmail.example.org"})
    session = GoogleConsentSession.create()
    redirect = "http://127.0.0.1:12345/oauth/callback"
    params = parse_qs(urlsplit(session.authorization_url(config, account, "fixture-client", redirect)).query)
    expected = base64.urlsafe_b64encode(hashlib.sha256(session.verifier.encode()).digest()).decode().rstrip("=")
    assert params["code_challenge"] == [expected]
    assert params["code_challenge_method"] == ["S256"]
    assert params["scope"] == ["https://www.googleapis.com/auth/gmail.readonly"]
    with pytest.raises(ProvisioningError):
        session.callback_code("/oauth/callback?state=wrong&code=fixture")
    administrator = Administrator()
    identity = "person@example.org"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = parse_qs(request.content.decode())
            assert body["code_verifier"] == [session.verifier]
            return httpx.Response(200, json={"access_token": "access-fixture", "refresh_token": "refresh-fixture", "scope": params["scope"][0]})
        return httpx.Response(200, json={"emailAddress": identity})

    async def run() -> None:
        nonlocal identity
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            target = "/oauth/callback?state=" + session.state + "&code=fixture"
            await complete_google_consent(config, account, Provider(), administrator, "client", session, target, redirect, client)
            assert administrator.writes[0][0] == account.credential_ref
            assert administrator.writes[0][1]["refresh_token"] == "refresh-fixture"
            identity = "other@example.org"
            with pytest.raises(ProvisioningError):
                await complete_google_consent(config, account, Provider(), administrator, "client", session, target, redirect, client)
            assert len(administrator.writes) == 1
    asyncio.run(run())
