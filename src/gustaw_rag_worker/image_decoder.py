"""Decode an allowlisted image in a resource-limited child process."""
from __future__ import annotations

import importlib
import io
import sys
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import cast

from PIL import Image, ImageOps


def main() -> int:
    if len(sys.argv) != 3:
        return 2
    path: Path = Path(sys.argv[1])
    pixels: int = int(sys.argv[2])
    if pixels <= 0:
        return 2
    Image.MAX_IMAGE_PIXELS = pixels
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    module = importlib.import_module("pillow_heif")
    opener = cast(Callable[[], None], getattr(module, "register_heif_opener"))
    opener()
    try:
        with Image.open(path, formats=["JPEG", "PNG", "WEBP", "HEIF"]) as source:
            if source.width * source.height > pixels or getattr(source, "n_frames", 1) != 1:
                return 1
            source.thumbnail((2048, 2048))
            oriented: Image.Image = ImageOps.exif_transpose(source)
            image: Image.Image = oriented.convert("RGB")
            output: io.BytesIO = io.BytesIO()
            image.save(output, format="JPEG", quality=85)
            data: bytes = output.getvalue()
            if len(data) > 8 * 1024 * 1024:
                return 1
            sys.stdout.buffer.write(data)
        return 0
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
