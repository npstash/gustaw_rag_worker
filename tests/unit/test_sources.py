"""Check safe source extraction and stable local discovery."""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path

import pytest

from gustaw_rag_worker.config import RecordingConfig
from gustaw_rag_worker.contracts import DocsLocator, MailLocator
from gustaw_rag_worker.sources import LocalRecordingConnector, SourceError, extract_docs, extract_mail


def test_local_stability_replay_and_complete_removal(tmp_path: Path) -> None:
    path = tmp_path / "call.m4a"
    path.write_bytes(b"audio")
    clock: list[float] = [100.0]
    connector = LocalRecordingConnector(RecordingConfig(id="phone", enabled=True, root=str(tmp_path),
        extensions=("m4a",), credential_ref=None), stable_seconds=60, max_bytes=100, missing_scans=2, clock=lambda: clock[0])
    first = asyncio.run(connector.scan(None))
    assert not first.events
    clock[0] = 160.0
    stable = asyncio.run(connector.scan(first.next_cursor))
    replay = asyncio.run(connector.scan(first.next_cursor))
    assert len(stable.events) == 1
    assert stable == replay
    assert asyncio.run(connector.fetch(stable.events[0])).content == b"audio"
    unchanged = asyncio.run(connector.scan(stable.next_cursor))
    assert not unchanged.events
    path.unlink()
    missing = asyncio.run(connector.scan(unchanged.next_cursor))
    assert not missing.events
    removed = asyncio.run(connector.scan(missing.next_cursor))
    assert removed.events[0].action == "delete"
    assert removed.events[0].source_generation == 2


def test_local_disappearing_root_cannot_propose_deletion(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    connector = LocalRecordingConnector(RecordingConfig(id="phone", enabled=True, root=str(root),
        extensions=("m4a",), credential_ref=None), stable_seconds=1, max_bytes=100, missing_scans=2)
    page = asyncio.run(connector.scan(None))
    root.rmdir()
    with pytest.raises(SourceError, match="recording_root_unavailable"):
        asyncio.run(connector.scan(page.next_cursor))


def test_local_fetch_refuses_changed_file_and_symlink(tmp_path: Path) -> None:
    path = tmp_path / "call.wav"
    path.write_bytes(b"first")
    clock: list[float] = [1.0]
    connector = LocalRecordingConnector(RecordingConfig(id="phone", enabled=True, root=str(tmp_path),
        extensions=(".wav",), credential_ref=None), stable_seconds=1, max_bytes=100, missing_scans=2, clock=lambda: clock[0])
    first = asyncio.run(connector.scan(None))
    clock[0] = 2.0
    stable = asyncio.run(connector.scan(first.next_cursor))
    path.write_bytes(b"second")
    with pytest.raises(SourceError, match="source_changed"):
        asyncio.run(connector.fetch(stable.events[0]))
    path.unlink()
    target = tmp_path / "other"
    target.write_bytes(b"other")
    path.symlink_to(target)
    with pytest.raises(OSError):
        asyncio.run(connector.fetch(stable.events[0]))


def _body(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def test_mail_prefers_plain_text_and_retains_part_locator() -> None:
    message: dict[str, object] = {"payload": {"mimeType": "multipart/alternative", "parts": [
        {"partId": "html", "mimeType": "text/html", "body": {"data": _body("<b>HTML duplicate</b>")}},
        {"partId": "plain", "mimeType": "text/plain", "body": {"data": _body("Plain evidence")}},
    ]}}
    result = extract_mail(message, 10000)
    assert result.extracted_text == "Plain evidence"
    assert result.evidence[0].locator == MailLocator(body_part_id="plain", start=0, end=14)


def test_mail_html_disables_active_content_and_records_attachment() -> None:
    message: dict[str, object] = {"payload": {"mimeType": "multipart/mixed", "parts": [
        {"partId": "html", "mimeType": "text/html", "body": {"data": _body('<p>Evidence</p><script>secret()</script><img src="https://remote.invalid/x">')}},
        {"partId": "file", "mimeType": "application/pdf", "filename": "invoice.pdf", "body": {"attachmentId": "abc", "size": 100}},
    ]}}
    result = extract_mail(message, 10000)
    assert result.extracted_text == "Evidence"
    assert result.warnings == ("attachment_metadata_only",)


def test_docs_traverses_nested_tabs_tables_footnotes_and_warnings() -> None:
    paragraph: dict[str, object] = {"paragraph": {"elements": [{"startIndex": 1, "endIndex": 6, "textRun": {"content": "Hello"}}]}}
    document: dict[str, object] = {"tabs": [{"tabProperties": {"tabId": "parent"}, "documentTab": {"body": {"content": [paragraph]}},
        "childTabs": [{"tabProperties": {"tabId": "child"}, "documentTab": {
            "body": {"content": [{"table": {"tableRows": [{"tableCells": [{"content": [paragraph]}]}]}}]},
            "footnotes": {"fn1": {"content": [paragraph]}}, "inlineObjects": {"image": {}}
        }}]}]}
    result = extract_docs(document, 10000)
    assert result.extracted_text == "HelloHelloHello"
    assert [item.locator for item in result.evidence] == [
        DocsLocator(tab_id="parent", start_index=1, end_index=6),
        DocsLocator(tab_id="child", start_index=1, end_index=6),
        DocsLocator(tab_id="child", start_index=1, end_index=6, segment_kind="footnote", segment_id="fn1"),
    ]
    assert result.warnings == ("docs_embedded_content_unresolved",)


def test_mail_snapshot_removes_attachment_data_and_unrelated_headers() -> None:
    message: dict[str, object] = {"payload": {"mimeType": "multipart/mixed", "headers": [
        {"name": "Subject", "value": "Kept"}, {"name": "Authorization", "value": "header-canary"}], "parts": [
        {"mimeType": "text/plain", "body": {"data": _body("Evidence")}},
        {"mimeType": "application/pdf", "filename": "document.pdf", "body": {"size": 10, "data": "attachment-canary"}},
    ]}}
    result = extract_mail(message, 10000)
    assert b"attachment-canary" not in result.content
    assert b"header-canary" not in result.content
    assert b"document.pdf" in result.content
    assert b"Kept" in result.content


def test_local_oversized_file_does_not_block_healthy_discovery(tmp_path: Path) -> None:
    (tmp_path / "large.wav").write_bytes(b"large")
    (tmp_path / "small.wav").write_bytes(b"ok")
    clock: list[float] = [1.0]
    connector = LocalRecordingConnector(RecordingConfig(id="phone", enabled=True, root=str(tmp_path),
        extensions=("wav",), credential_ref=None), stable_seconds=1, max_bytes=2, missing_scans=2, clock=lambda: clock[0])
    first = asyncio.run(connector.scan(None))
    clock[0] = 2.0
    stable = asyncio.run(connector.scan(first.next_cursor))
    assert len(stable.events) == 2
    large = next(event for event in stable.events if event.native_id == "large.wav")
    small = next(event for event in stable.events if event.native_id == "small.wav")
    with pytest.raises(SourceError, match="source_too_large"):
        asyncio.run(connector.fetch(large))
    assert asyncio.run(connector.fetch(small)).content == b"ok"


def test_docs_locator_preserves_heading_path() -> None:
    document: dict[str, object] = {"body": {"content": [
        {"paragraph": {"paragraphStyle": {"namedStyleType": "HEADING_1"}, "elements": [
            {"startIndex": 1, "endIndex": 7, "textRun": {"content": "Title\n"}},
        ]}},
        {"paragraph": {"elements": [{"startIndex": 7, "endIndex": 15, "textRun": {"content": "Evidence"}}]}},
    ]}}
    result = extract_docs(document, 10000)
    locator = result.evidence[-1].locator
    assert isinstance(locator, DocsLocator)
    assert locator.heading_path == ("Title",)
