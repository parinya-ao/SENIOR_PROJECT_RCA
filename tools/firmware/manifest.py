"""Deterministic firmware manifest entries and atomic, never-overwriting publication."""

import json
import os
import tempfile
from pathlib import Path
from typing import TypedDict

from tools.core.errors import FirmwareError
from tools.firmware.domain import FirmwareImage


class ImageFacts(TypedDict):
    """Build-deterministic facts about one prepared image; no secrets, no timings."""

    start: int
    end: int
    size: int
    sha256: str
    crc32: int
    page_count: int


def facts(image: FirmwareImage) -> ImageFacts:
    """Return the deterministic description of ``image``."""
    return {
        "start": image.start,
        "end": image.end,
        "size": image.size,
        "sha256": image.sha256,
        "crc32": image.crc32,
        "page_count": image.page_count,
    }


def serialise(entry: ImageFacts) -> bytes:
    """Return the canonical JSON bytes used for fingerprints."""
    return (json.dumps(entry, sort_keys=True, indent=2) + "\n").encode()


def publish(path: Path, data: bytes) -> None:
    """Write ``data`` atomically; identical re-publication is a no-op, a change is refused."""
    if path.exists():
        if path.read_bytes() == data:
            return
        msg = f"refusing to overwrite approved artifact {path}"
        raise FirmwareError(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".publish-")
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.link(temporary, path)
    except FileExistsError as exc:
        msg = f"refusing to overwrite approved artifact {path}"
        raise FirmwareError(msg) from exc
    finally:
        Path(temporary).unlink(missing_ok=True)
