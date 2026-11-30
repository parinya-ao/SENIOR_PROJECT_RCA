"""Prepare the Receiver's SD card in place to the canonical FOTA layout, through its own MCU.

The canonical bytes come from the reference simulation (MBR, FAT32, GOLDEN.HDR placeholder), so
the layout is never re-implemented here. Only the MBR and the filesystem metadata are written;
the raw staging and Golden slots are left for ``hil provision``.
"""

import json
import os
import struct
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from tools.adapters.commands import ROOT
from tools.fota_hil import authorize, digest, sha
from tools.fota_media import HEADER_BYTES, SECTOR_BYTES, Stream, golden_header_offset, inspect_sd
from tools.generation import protocol as fota_config
from tools.firmware.artifacts import CONFIG

POC_ROOT = Path(os.environ.get("POC_ROOT", ROOT.parent / "POC_protocol_FOTA"))
PLAN = "plan.json"
MEDIA = "media.bin"
BACKUP = "old-sectors.bin"
FAT_START_OFFSET = 454  # partition 1 start LBA inside the MBR
CHUNK_SECTORS = 64
BUILD_IMAGE = f"""
import sys
from pathlib import Path
from simulation.sd_disk import DiskImage
from simulation.sd_fat import FatCard

path = Path(sys.argv[1])
DiskImage.create(path)
with DiskImage(path) as disk:
    disk.initialize()
    with FatCard(disk) as card:
        card.format()
        card.mount()
        with card.open("GOLDEN.HDR", "new") as handle:
            handle.write(bytes({HEADER_BYTES}))
            handle.sync()
"""


class Card(Stream, Protocol):
    """A card that can also be written."""

    sectors: int

    def write(self, data: bytes) -> int:
        """Write at the position."""


def canonical_image(path: Path) -> None:
    """Build the canonical 64 MiB card image with the reference's own formatter."""
    python = POC_ROOT / ".venv/bin/python"
    if not python.exists():
        msg = f"reference environment missing: {python}"
        raise OSError(msg)
    env = {"PYTHONPATH": "src", "PATH": os.environ["PATH"]}
    path.unlink(missing_ok=True)
    subprocess.run([str(python), "-c", BUILD_IMAGE, str(path)], cwd=POC_ROOT, env=env, check=True)  # noqa: S603


def media_ranges(image: Stream, sectors: int, config: dict[str, Any]) -> list[tuple[int, int]]:
    """Return (start, count) ranges: the MBR, then the FAT32 metadata through GOLDEN.HDR."""
    inspect_sd(image, sectors, config)
    header = golden_header_offset(image, sectors, config) // SECTOR_BYTES
    image.seek(0)
    fat_start = struct.unpack_from("<I", image.read(SECTOR_BYTES), FAT_START_OFFSET)[0]
    return [(0, 1), (fat_start, header + 1 - fat_start)]


def plan_digest(plan: dict[str, Any]) -> str:
    """The approval digest of one preparation plan."""
    return digest(plan)


def _read_ranges(card: Stream, ranges: list[tuple[int, int]], emit: Callable[[str], None]) -> bytes:
    out = bytearray()
    for start, count in ranges:
        card.seek(start * SECTOR_BYTES)
        for done in range(0, count, CHUNK_SECTORS):
            out += card.read(min(CHUNK_SECTORS, count - done) * SECTOR_BYTES)
            emit(f"read {start + min(done + CHUNK_SECTORS, count)}/{start + count}")
    return bytes(out)


def prepare(
    card: Card,
    serial: str,
    image: Path,
    folder: Path,
    emit: Callable[[str], None] = lambda _: None,
) -> dict[str, Any]:
    """Save the sectors that will be erased, stage the canonical bytes and return the plan."""
    config = fota_config.load(CONFIG)
    with image.open("rb") as stream:
        ranges = media_ranges(stream, image.stat().st_size // SECTOR_BYTES, config)
        media = bytearray()
        for start, count in ranges:
            stream.seek(start * SECTOR_BYTES)
            media += stream.read(count * SECTOR_BYTES)
    old = _read_ranges(card, ranges, emit)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / MEDIA).write_bytes(bytes(media))
    (folder / BACKUP).write_bytes(old)
    plan = {
        "operation": "sd-prepare",
        "receiver_serial": serial,
        "card_sectors": card.sectors,
        "ranges": [list(item) for item in ranges],
        "old_mbr_sha256": sha(old[:SECTOR_BYTES]),
        "backup": BACKUP,
        "backup_sha256": sha(old),
        "media": MEDIA,
        "media_sha256": sha(bytes(media)),
    }
    (folder / PLAN).write_text(json.dumps(plan, indent=2, sort_keys=True))
    return plan


def apply(
    card: Card,
    approval: str | None,
    folder: Path,
    emit: Callable[[str], None] = lambda _: None,
) -> None:
    """Write the staged media under the exact plan digest, then prove the layout is canonical."""
    plan = json.loads((folder / PLAN).read_text())
    authorize(approval, plan)
    media = (folder / plan["media"]).read_bytes()
    if sha(media) != plan["media_sha256"] or card.sectors != plan["card_sectors"]:
        msg = "staged media or card capacity differs from the approved plan"
        raise ValueError(msg)
    card.seek(0)
    if sha(card.read(SECTOR_BYTES)) != plan["old_mbr_sha256"]:
        msg = "card MBR changed since the plan was prepared; prepare again"
        raise ValueError(msg)
    offset = 0
    for start, count in plan["ranges"]:
        for done in range(0, count, CHUNK_SECTORS):
            sectors = min(CHUNK_SECTORS, count - done)
            card.seek((start + done) * SECTOR_BYTES)
            data = media[offset : offset + sectors * SECTOR_BYTES]
            if card.write(data) != len(data):
                msg = "short SD write"
                raise OSError(msg)
            offset += len(data)
            emit(f"wrote {start + done + sectors}/{start + count}")
    config = fota_config.load(CONFIG)
    inspect_sd(card, card.sectors, config)
    golden_header_offset(card, card.sectors, config)
