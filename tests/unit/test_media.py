"""Check real media decoder boundaries with synthetic data."""
from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path

import pytest
from PIL import Image

from gustaw_rag_worker.contracts import EvidenceChunk, PhotoDescription, Summary, TranscriptTurn
from gustaw_rag_worker.media import FFmpegMediaProcessor
from gustaw_rag_worker.models import ModelError


class AudioFixtureModel:
    async def transcribe(self, audio: bytes, filename: str) -> tuple[TranscriptTurn, ...]:
        with wave.open(io.BytesIO(audio), "rb") as source:
            duration: float = source.getnframes() / source.getframerate()
        return (TranscriptTurn(speaker_label="S1", start_seconds=0.0, end_seconds=duration,
                               text="synthetic speech", part_id="0", speaker_alignment_status="unaligned"),)

    async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
        raise NotImplementedError

    async def describe(self, image: bytes, media_type: str) -> PhotoDescription:
        raise NotImplementedError

    async def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        raise NotImplementedError


def wave_bytes(seconds: int) -> bytes:
    result: io.BytesIO = io.BytesIO()
    with wave.open(result, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x00\x00" * 16000 * seconds)
    return result.getvalue()


def test_audio_split_preserves_absolute_time_and_scoped_labels(tmp_path: Path) -> None:
    processor: FFmpegMediaProcessor = FFmpegMediaProcessor(AudioFixtureModel(), tmp_path, part_bytes=70000, overlap_seconds=1)
    turns: tuple[TranscriptTurn, ...] = asyncio.run(processor.audio(wave_bytes(5)))
    assert len(turns) > 1
    assert turns[-1].end_seconds == pytest.approx(5.0)
    assert len({turn.speaker_label for turn in turns}) == len(turns)
    assert all(turn.speaker_alignment_status == "unaligned" for turn in turns)
    assert all(left.end_seconds <= right.start_seconds for left, right in zip(turns, turns[1:]))


def test_playlist_cannot_read_another_file(tmp_path: Path) -> None:
    private: Path = tmp_path / "private.wav"
    private.write_bytes(wave_bytes(1))
    payload: bytes = f"ffconcat version 1.0\nfile '{private}'\n".encode()
    processor: FFmpegMediaProcessor = FFmpegMediaProcessor(AudioFixtureModel(), tmp_path / "decode")
    with pytest.raises(ModelError, match="invalid_audio"):
        asyncio.run(processor.audio(payload))


def test_photo_pixel_limit_and_output_format(tmp_path: Path) -> None:
    output: io.BytesIO = io.BytesIO()
    Image.new("RGB", (64, 64), "red").save(output, format="PNG")
    strict: FFmpegMediaProcessor = FFmpegMediaProcessor(AudioFixtureModel(), tmp_path, max_pixels=1024)
    with pytest.raises(ModelError, match="invalid_image"):
        asyncio.run(strict.photo(output.getvalue()))
    normal: FFmpegMediaProcessor = FFmpegMediaProcessor(AudioFixtureModel(), tmp_path, max_pixels=4096)
    converted: bytes = asyncio.run(normal.photo(output.getvalue()))
    with Image.open(io.BytesIO(converted)) as decoded:
        assert decoded.format == "JPEG"
        assert decoded.size == (64, 64)
