"""Normalize media with bounded subprocess output and preserve recording time."""
from __future__ import annotations

import asyncio
import io
import sys
import tempfile
import wave
from pathlib import Path
from typing import Protocol

from gustaw_rag_worker.contracts import TranscriptTurn
from gustaw_rag_worker.models import ModelAdapter, ModelError


class MediaProcessor(Protocol):
    async def audio(self, content: bytes) -> tuple[TranscriptTurn, ...]: ...
    async def photo(self, content: bytes) -> bytes: ...


class FFmpegMediaProcessor:
    def __init__(self, model: ModelAdapter, root: Path, *, part_bytes: int = 24000000,
                 overlap_seconds: int = 2, timeout: float = 14400.0, max_pixels: int = 40000000) -> None:
        if part_bytes < 65536 or overlap_seconds < 0 or overlap_seconds * 32000 >= part_bytes - 4096:
            raise ValueError("Invalid audio partition bounds")
        self.model: ModelAdapter = model
        self.root: Path = root
        self.part_bytes: int = ((part_bytes - 4096) // 2) * 2
        self.overlap_bytes: int = overlap_seconds * 32000
        self.timeout: float = timeout
        self.max_pixels: int = max_pixels

    @staticmethod
    def _wave(pcm: bytes) -> bytes:
        stream: io.BytesIO = io.BytesIO()
        with wave.open(stream, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(16000)
            output.writeframes(pcm)
        return stream.getvalue()

    async def audio(self, content: bytes) -> tuple[TranscriptTurn, ...]:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            source: Path = Path(directory) / "source"
            source.write_bytes(content)
            try:
                process: asyncio.subprocess.Process = await asyncio.wait_for(asyncio.create_subprocess_exec(
                    sys.executable, "-m", "gustaw_rag_worker.decoder_runner",
                    "ffmpeg", "-nostdin", "-v", "error", "-max_alloc", "67108864",
                    "-format_whitelist", "wav,mp3,mov,ogg,flac", "-protocol_whitelist", "file,pipe",
                    "-i", str(source), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                ), timeout=min(self.timeout, 30.0))
            except (OSError, TimeoutError):
                raise ModelError("media_decoder_unavailable") from None
            turns: list[TranscriptTurn] = []
            offset_bytes: int = 0
            previous: bytes = b""
            part: int = 0
            try:
                async with asyncio.timeout(self.timeout):
                    if process.stdout is None:
                        raise ModelError("media_decoder_unavailable")
                    while True:
                        wanted: int = self.part_bytes - len(previous)
                        try:
                            fresh: bytes = await process.stdout.readexactly(wanted)
                        except asyncio.IncompleteReadError as error:
                            fresh = error.partial
                        if not fresh:
                            break
                        if len(fresh) % 2:
                            raise ModelError("invalid_decoded_audio")
                        pcm: bytes = previous + fresh
                        decoded: tuple[TranscriptTurn, ...] = await self.model.transcribe(self._wave(pcm), f"part-{part}.wav")
                        offset: float = offset_bytes / 32000
                        boundary: float = (offset_bytes + len(previous)) / 32000
                        for turn in decoded:
                            absolute_end: float = offset + turn.end_seconds
                            if part > 0 and absolute_end <= boundary:
                                continue
                            if turn.end_seconds > len(pcm) / 32000 + 0.1:
                                raise ModelError("audio_time_outside_part")
                            turns.append(turn.model_copy(update={
                                "start_seconds": max(offset + turn.start_seconds, boundary if part else 0.0),
                                "end_seconds": absolute_end,
                                "part_id": str(part),
                                "speaker_label": f"p{part}:{turn.speaker_label}",
                                "speaker_alignment_status": "unavailable" if turn.speaker_alignment_status == "unavailable" else "unaligned",
                            }))
                        previous = pcm[-self.overlap_bytes:] if self.overlap_bytes else b""
                        offset_bytes += len(pcm) - len(previous)
                        part += 1
                    if await process.wait() != 0:
                        raise ModelError("invalid_audio")
            except TimeoutError:
                raise ModelError("audio_timeout", retryable=True) from None
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            if not turns:
                raise ModelError("diarization_unavailable")
            return tuple(turns)

    async def photo(self, content: bytes) -> bytes:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=self.root) as directory:
            source: Path = Path(directory) / "source"
            source.write_bytes(content)
            try:
                process: asyncio.subprocess.Process = await asyncio.wait_for(asyncio.create_subprocess_exec(
                    sys.executable, "-m", "gustaw_rag_worker.decoder_runner",
                    sys.executable, "-m", "gustaw_rag_worker.image_decoder", str(source), str(self.max_pixels),
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                ), timeout=min(self.timeout, 30.0))
            except (OSError, TimeoutError):
                raise ModelError("media_decoder_unavailable") from None
            output: bytearray = bytearray()
            try:
                async with asyncio.timeout(min(self.timeout, 60.0)):
                    if process.stdout is None:
                        raise ModelError("media_decoder_unavailable")
                    while data := await process.stdout.read(65536):
                        if len(output) + len(data) > 8 * 1024 * 1024:
                            raise ModelError("image_size_limit")
                        output.extend(data)
                    if await process.wait() != 0 or not output:
                        raise ModelError("invalid_image")
            except TimeoutError:
                raise ModelError("image_decode_timeout") from None
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
            return bytes(output)

