"""Validate shared SD geometry and encode authenticated factory metadata."""

import binascii
import hmac
import struct
from typing import Any, BinaryIO

SECTOR_BYTES = 512
FAT32_TYPES = (0x0B, 0x0C)
FAT32_MIN_CLUSTERS = 65525
FAT32_MAX_CLUSTERS = 0x0FFFFFF4
FAT32_MAX_CLUSTER_SECTORS = 128
FAT32_FIRST_CLUSTER = 2
SECTOR_SIGNATURE = b"\x55\xaa"
METADATA_MARKER = b"IWFOTA\x01\x00"
GOLDEN_LABEL = b"IWING-FOTA-GOLDEN-IMAGE-v1"
KEY_BYTES = 32


def image_header(image: bytes, key: bytes, version: int, session: int = 1) -> bytes:
    """Seal exact image bytes with the existing encoded HEADER format."""
    crc = binascii.crc32(image)
    metadata = struct.pack("<BIII", 1, version, len(image), crc)
    tag = hmac.digest(key, metadata + image, "sha256")
    header = struct.pack("<BBIIII", 1, 1, session, len(image), version, crc) + tag
    return header + struct.pack("<H", binascii.crc_hqx(header, 0xFFFF))


def golden_key(key: bytes, device: int, key_version: int) -> bytes:
    """Derive the local recovery key with the firmware's label and context."""
    context = struct.pack("<IB", device, key_version)
    return hmac.digest(key, b"\0\0\0\1" + GOLDEN_LABEL + b"\0" + context + b"\0\0\1\0", "sha256")


def _sector(stream: BinaryIO, index: int) -> bytes:
    stream.seek(index * SECTOR_BYTES)
    data = stream.read(SECTOR_BYTES)
    if len(data) != SECTOR_BYTES or data[-2:] != SECTOR_SIGNATURE:
        msg = f"invalid SD signature at sector {index}"
        raise ValueError(msg)
    return data


def _partition_entries(mbr: bytes, capacity: int) -> list[tuple[int, int, int]]:
    entries: list[tuple[int, int, int]] = []
    for offset in range(446, 510, 16):
        flag, kind, start, count = struct.unpack_from("<B3xB3xII", mbr, offset)
        if kind == 0 and (flag or start or count):
            msg = "malformed empty MBR partition"
            raise ValueError(msg)
        if kind and (flag not in (0, 0x80) or start == 0 or count == 0 or start + count > capacity):
            msg = "MBR partition exceeds card capacity or has invalid flags"
            raise ValueError(msg)
        if kind and any(
            other and start < pos + size and pos < start + count for other, pos, size in entries
        ):
            msg = "overlapping MBR partitions"
            raise ValueError(msg)
        entries.append((kind, start, count))
    return entries


def _fat32_extent(bpb: bytes, extent: int) -> None:
    sector_bytes, per_cluster, reserved, fats, roots, total16, _, fat16 = struct.unpack_from(
        "<HBHBHHBH",
        bpb,
        11,
    )
    total, fat_size = struct.unpack_from("<II", bpb, 32)
    root = struct.unpack_from("<I", bpb, 44)[0]
    if (
        sector_bytes != SECTOR_BYTES
        or not 0 < per_cluster <= FAT32_MAX_CLUSTER_SECTORS
        or per_cluster & (per_cluster - 1)
        or not reserved
        or fats not in (1, 2)
        or roots
        or total16
        or fat16
        or not fat_size
        or not reserved + fats * fat_size < total <= extent
    ):
        msg = "FAT32 BPB exceeds partition 1 or uses unsupported geometry"
        raise ValueError(msg)
    clusters = (total - reserved - fats * fat_size) // per_cluster
    if (
        not FAT32_MIN_CLUSTERS <= clusters <= FAT32_MAX_CLUSTERS
        or not FAT32_FIRST_CLUSTER <= root < clusters + FAT32_FIRST_CLUSTER
        or fat_size * (SECTOR_BYTES // 4) < clusters + 2
    ):
        msg = "invalid FAT32 cluster span or root"
        raise ValueError(msg)


def inspect_sd(stream: BinaryIO, capacity: int, config: dict[str, Any]) -> int:
    """Return a validated partition-2 physical byte base."""
    fat, raw, *_ = _partition_entries(_sector(stream, 0), capacity)
    storage = config["fota"]["storage"]
    if fat[0] not in FAT32_TYPES or raw[0] != storage["raw_partition_type"]:
        msg = "partition 1 must be FAT32 and partition 2 must be the reserved raw type"
        raise ValueError(msg)
    if raw[2] * SECTOR_BYTES < storage["extent"]:
        msg = "raw partition is too small for both slots and metadata"
        raise ValueError(msg)
    _fat32_extent(_sector(stream, fat[1]), fat[2])
    return raw[1] * SECTOR_BYTES
