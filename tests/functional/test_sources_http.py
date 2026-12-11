"""Exercise connector API contracts with bounded HTTP transport fixtures."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from maya_auth import CredentialStore
from rig import CREDENTIALS

from gustaw_rag_worker.config import GoogleAccountConfig, GoogleConfig, NextcloudConfig
from gustaw_rag_worker.credentials import Secrets
from gustaw_rag_worker.sources import GmailConnector, GoogleDocsConnector, GoogleOAuth, NextcloudWebDAVConnector, SourceError


def _account() -> GoogleAccountConfig:
    return GoogleAccountConfig(id="personal", email="user@example.test", client_id_secret="google_personal_client_id",
        client_secret_secret="google_personal_client_secret", refresh_token_secret="google_personal_refresh_token", gmail_enabled=True,
        docs_enabled=True, gmail_query="-in:trash -in:spam", drive_folders=(), shared_drive_ids=())


def _config() -> GoogleConfig:
    return GoogleConfig(oauth_authorize_url="https://accounts.google.test/auth", oauth_token_url="https://oauth2.google.test/token",
        gmail_base_url="https://gmail.google.test/gmail/v1", drive_base_url="https://drive.google.test/drive/v3",
        docs_base_url="https://docs.google.test/v1", cloud_project_id="project", accounts=(_account(),), scopes=())


def _response(value: object) -> httpx.Response:
    return httpx.Response(200, json=value)


def _message(native_id: str, revision: str = "10", *, labels: tuple[str, ...] = ()) -> dict[str, object]:
    return {"id": native_id, "historyId": revision, "internalDate": "1700000000000", "labelIds": list(labels),
            "payload": {"mimeType": "text/plain", "partId": "0", "headers": [{"name": "Subject", "value": "Test"}],
                        "body": {"data": "RXZpZGVuY2U"}}}


def test_gmail_pagination_history_replay_and_filtered_updates(store: CredentialStore) -> None:
    requests: list[str] = []
    history_round: list[int] = [0]
    revision: list[str] = ["10"]
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        path = request.url.path
        if path == "/token":
            return _response({"access_token": "access", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer access"
        if path.endswith("/profile"):
            return _response({"emailAddress": "user@example.test", "historyId": "10"})
        if path.endswith("/messages"):
            if request.url.params.get("pageToken") == "page2":
                return _response({"messages": [{"id": "b"}]})
            return _response({"messages": [{"id": "a"}], "nextPageToken": "page2"})
        if path.endswith("/messages/a"):
            return _response(_message("a", revision[0], labels=("TRASH",) if history_round[0] else ()))
        if path.endswith("/messages/b"):
            return _response(_message("b"))
        if path.endswith("/history"):
            assert request.url.params["startHistoryId"] in (("10", "11") if history_round[0] == 0 else ("11",))
            if history_round[0] == 0:
                return _response({"historyId": "11", "history": []})
            return _response({"historyId": "12", "history": [{"id": "12", "labelsAdded": [{"message": {"id": "a"}, "labelIds": ["TRASH"]}]}]})
        raise AssertionError(path)
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            oauth = GoogleOAuth(client, Secrets(store=store, credentials=CREDENTIALS), _account(), _config(), max_bytes=10000)
            connector = GmailConnector(_account(), _config(), oauth, max_bytes=10000, missing_scans=2, clock=lambda: 100.0)
            first = await connector.scan(None)
            assert not first.complete and [event.native_id for event in first.events] == ["a"]
            assert await connector.scan(None) == first
            second = await connector.scan(first.next_cursor)
            assert [event.native_id for event in second.events] == ["b"]
            caught_up = await connector.scan(second.next_cursor)
            assert caught_up.complete and not caught_up.events
            unchanged = await connector.scan(caught_up.next_cursor)
            assert unchanged.complete and not unchanged.events
            history_round[0] = 1
            revision[0] = "12"
            filtered = await connector.scan(unchanged.next_cursor)
            assert [event.action for event in filtered.events] == ["delete"]
            assert filtered.events[0].source_generation == 3
    asyncio.run(run())
    assert sum("/token" in url for url in requests) == 1


def test_gmail_expired_history_restarts_without_deletion(store: CredentialStore) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/token":
            return _response({"access_token": "access", "expires_in": 3600})
        if request.url.path.endswith("/profile"):
            return _response({"emailAddress": "user@example.test", "historyId": "10"})
        if request.url.path.endswith("/messages"):
            return _response({"messages": [{"id": "a"}]})
        if request.url.path.endswith("/messages/a"):
            return _response(_message("a"))
        return httpx.Response(404)
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            oauth = GoogleOAuth(client, Secrets(store=store, credentials=CREDENTIALS), _account(), _config(), max_bytes=10000)
            connector = GmailConnector(_account(), _config(), oauth, max_bytes=10000, missing_scans=2)
            page = await connector.scan(None)
            expired = await connector.scan(page.next_cursor)
            assert not expired.complete and not expired.events
            restarted = await connector.scan(expired.next_cursor)
            assert not restarted.events
    asyncio.run(run())


def test_docs_inventory_changes_nested_tabs_and_snapshot_validation(store: CredentialStore) -> None:
    metadata: dict[str, object] = {"id": "doc", "name": "Document", "mimeType": "application/vnd.google-apps.document",
        "version": "1", "modifiedTime": "2026-01-01T00:00:00Z", "parents": []}
    reads: list[int] = [0]
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token":
            return _response({"access_token": "access", "expires_in": 3600})
        if path.endswith("/about"):
            return _response({"user": {"emailAddress": "user@example.test"}})
        if path.endswith("/changes/startPageToken"):
            return _response({"startPageToken": "start"})
        if path.endswith("/files"):
            return _response({"files": [metadata]})
        if path.endswith("/changes"):
            assert request.url.params["pageToken"] == "start"
            return _response({"changes": [], "newStartPageToken": "next"})
        if path.endswith("/files/doc"):
            reads[0] += 1
            return _response(metadata)
        if path.endswith("/documents/doc"):
            assert request.url.params["includeTabsContent"] == "true"
            return _response({"tabs": [{"tabProperties": {"tabId": "t1"}, "documentTab": {"body": {"content": [
                {"paragraph": {"elements": [{"startIndex": 1, "endIndex": 5, "textRun": {"content": "Text"}}]}}
            ]}}}]})
        raise AssertionError(path)
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            oauth = GoogleOAuth(client, Secrets(store=store, credentials=CREDENTIALS), _account(), _config(), max_bytes=10000)
            connector = GoogleDocsConnector(_account(), _config(), oauth, max_bytes=10000, missing_scans=2)
            inventory = await connector.scan(None)
            caught_up = await connector.scan(inventory.next_cursor)
            assert caught_up.complete
            fetched = await connector.fetch(inventory.events[0])
            assert fetched.extracted_text == "Text"
            assert reads[0] == 2
            metadata["version"] = "2"
            with pytest.raises(SourceError, match="source_changed"):
                await connector.fetch(inventory.events[0])
    asyncio.run(run())


def test_oauth_rotation_blocks_and_tokens_remain_per_account(store: CredentialStore) -> None:
    count: list[int] = [0]
    def handler(request: httpx.Request) -> httpx.Response:
        count[0] += 1
        return _response({"access_token": "access", "expires_in": 3600, "refresh_token": "replacement"})
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            oauth = GoogleOAuth(client, Secrets(store=store, credentials=CREDENTIALS), _account(), _config(), max_bytes=10000)
            with pytest.raises(SourceError, match="refresh_token_update_required"):
                await oauth.get("https://gmail.google.test/gmail/v1/users/me/profile")
            with pytest.raises(SourceError, match="blocked_authorization"):
                await oauth.get("https://gmail.google.test/gmail/v1/users/me/profile")
    asyncio.run(run())
    assert count[0] == 1


def _webdav() -> NextcloudConfig:
    return NextcloudConfig(enabled=True, base_url="https://nextcloud.test", webdav_root="/remote.php/dav/files/user",
        folders=("Photos",), username_secret="nextcloud_username", app_password_secret="nextcloud_app_password",
        extensions=("jpg",))


def _xml(href: str = "/remote.php/dav/files/user/Photos/a.jpg") -> bytes:
    return ('<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:response><d:href>' + href +
        '</d:href><d:propstat><d:status>HTTP/1.1 200 OK</d:status><d:prop><d:getetag>"v1"</d:getetag>'
        '<d:resourcetype/><oc:fileid>42</oc:fileid></d:prop></d:propstat></d:response></d:multistatus>').encode()


def test_webdav_stable_identity_revision_and_read_only_methods(store: CredentialStore) -> None:
    methods: list[str] = []
    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "PROPFIND":
            assert request.headers["depth"] == "1"
            return httpx.Response(207, content=_xml())
        assert request.headers["if-match"] == '"v1"'
        return httpx.Response(200, content=b"image", headers={"etag": '"v1"', "content-type": "image/jpeg"})
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = NextcloudWebDAVConnector(_webdav(), client, Secrets(store=store, credentials=CREDENTIALS), max_bytes=10000, missing_scans=2)
            page = await connector.scan(None)
            assert page.complete and page.events[0].native_id == "42"
            result = await connector.fetch(page.events[0])
            assert result.content == b"image"
    asyncio.run(run())
    assert methods == ["PROPFIND", "GET"]


@pytest.mark.parametrize("href", ["https://evil.test/a.jpg", "/remote.php/dav/files/user/Photos/%2e%2e/a.jpg", "/outside/a.jpg"])
def test_webdav_rejects_external_and_escaping_hrefs(href: str, store: CredentialStore) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(207, content=_xml(href)))) as client:
            connector = NextcloudWebDAVConnector(_webdav(), client, Secrets(store=store, credentials=CREDENTIALS), max_bytes=10000, missing_scans=2)
            with pytest.raises(SourceError, match="unsafe_"):
                await connector.scan(None)
    asyncio.run(run())


def test_bounded_fetch_rejects_oversized_webdav_body(store: CredentialStore) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PROPFIND":
            return httpx.Response(207, content=_xml())
        return httpx.Response(200, content=b"x" * 10001, headers={"etag": '"v1"'})
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            connector = NextcloudWebDAVConnector(_webdav(), client, Secrets(store=store, credentials=CREDENTIALS), max_bytes=10000, missing_scans=2)
            page = await connector.scan(None)
            with pytest.raises(SourceError, match="source_too_large"):
                await connector.fetch(page.events[0])
    asyncio.run(run())


@pytest.mark.parametrize("kind", ["mail", "docs"])
def test_google_delta_preserves_other_documents_and_empty_inventories_confirm_absence(kind: str, store: CredentialStore) -> None:
    clock: list[float] = [1.0]
    empty: list[bool] = [False]
    revision: list[int] = [1]
    def doc(native_id: str) -> dict[str, object]:
        return {"id": native_id, "name": native_id, "mimeType": "application/vnd.google-apps.document", "version": str(revision[0]), "parents": []}
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/token":
            return _response({"access_token": "access", "expires_in": 3600})
        if path.endswith("/profile"):
            return _response({"emailAddress": "user@example.test", "historyId": "10"})
        if path.endswith("/about"):
            return _response({"user": {"emailAddress": "user@example.test"}})
        if path.endswith("/changes/startPageToken"):
            return _response({"startPageToken": "start"})
        if path.endswith("/messages"):
            return _response({"messages": [] if empty[0] else [{"id": "a"}, {"id": "b"}]})
        if path.endswith("/files"):
            return _response({"files": [] if empty[0] else [doc("a"), doc("b")]})
        if "/messages/" in path:
            return _response(_message(path.rsplit("/", 1)[1], str(revision[0])))
        if path.endswith("/history"):
            records: list[object] = [] if empty[0] or revision[0] == 1 else [{"messagesAdded": [{"message": {"id": "a"}}]}]
            return _response({"historyId": "10", "history": records})
        if path.endswith("/changes"):
            changes: list[object] = [] if empty[0] or revision[0] == 1 else [{"fileId": "a", "file": doc("a")}]
            return _response({"newStartPageToken": "start", "changes": changes})
        raise AssertionError(path)
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            oauth = GoogleOAuth(client, Secrets(store=store, credentials=CREDENTIALS), _account(), _config(), max_bytes=10000)
            source: GmailConnector | GoogleDocsConnector
            if kind == "mail":
                source = GmailConnector(_account(), _config(), oauth, max_bytes=10000, missing_scans=2, reconcile_seconds=10, clock=lambda: clock[0])
            else:
                source = GoogleDocsConnector(_account(), _config(), oauth, max_bytes=10000, missing_scans=2, reconcile_seconds=10, clock=lambda: clock[0])
            inventory = await source.scan(None)
            assert {event.native_id for event in inventory.events} == {"a", "b"}
            page = await source.scan(inventory.next_cursor)
            assert page.complete
            for count in (2, 3):
                revision[0] = count
                page = await source.scan(page.next_cursor)
                assert [(event.native_id, event.action) for event in page.events] == [("a", "upsert")]
            empty[0] = True
            clock[0] = 100.0
            inventory = await source.scan(page.next_cursor)
            assert not inventory.events and not inventory.complete
            first_empty = await source.scan(inventory.next_cursor)
            assert first_empty.complete and not first_empty.events
            clock[0] = 200.0
            inventory = await source.scan(first_empty.next_cursor)
            second_empty = await source.scan(inventory.next_cursor)
            assert second_empty.complete
            assert {(event.native_id, event.action) for event in second_empty.events} == {("a", "delete"), ("b", "delete")}
    asyncio.run(run())


def test_source_retry_after_is_bounded_to_finite_values(store: CredentialStore) -> None:
    async def run(value: str, expected: float | None) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": value})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            source = NextcloudWebDAVConnector(_webdav(), client, Secrets(store=store, credentials=CREDENTIALS), max_bytes=10000, missing_scans=2)
            with pytest.raises(SourceError) as caught:
                await source.scan(None)
            assert caught.value.retryable
            assert caught.value.retry_after_seconds == expected
    for value, expected in (("120", 120.0), ("inf", None), ("nan", None)):
        asyncio.run(run(value, expected))


def test_source_absolute_response_timeout(store: CredentialStore) -> None:
    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for _ in range(5):
                await asyncio.sleep(0.02)
                yield b"x"
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(207, stream=SlowBody())
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=0.03) as client:
            source = NextcloudWebDAVConnector(_webdav(), client, Secrets(store=store, credentials=CREDENTIALS), max_bytes=10000, missing_scans=2)
            with pytest.raises(SourceError, match="source_network_error"):
                await source.scan(None)
    asyncio.run(run())
