"""Validate shared SD geometry and encode authenticated factory metadata."""

import binascii
import hmac
import struct
from typing import Any, Protocol

SECTOR_BYTES = 512
FAT32_TYPES = (0x0B, 0x0C)
FAT32_MIN_CLUSTERS = 65525
FAT32_MAX_CLUSTERS = 0x0FFFFFF4
FAT32_MAX_CLUSTER_SECTORS = 128
FAT32_FIRST_CLUSTER = 2
SECTOR_SIGNATURE = b"\x55\xaa"
GOLDEN_LABEL = b"IWING-FOTA-GOLDEN-IMAGE-v1"
KEY_BYTES = 32
HEADER_BYTES = struct.calcsize("<BBIIII32sH")
GOLDEN_SHORT_NAME = b"GOLDEN  HDR"
FAT32_END = 0x0FFFFFF8
FAT_ENTRY_BYTES = 4


class Stream(Protocol):
    """Seekable bytes: a card block device, or the card served by the Receiver's own firmware."""

    def seek(self, offset: int, whence: int = 0) -> int:
        """Move the position."""

    def read(self, size: int, /) -> bytes:
        """Read up to ``size`` bytes."""


class Card(Stream, Protocol):
    """A card that can also be written and made durable."""

    sectors: int

    def write(self, data: bytes, /) -> int:
        """Write at the position."""

    def sync(self) -> None:
        """Make every write durable."""


def receiver_eeprom(active: bytes, golden: bytes, config: dict[str, Any]) -> bytes:
    """Encode the canonical initial Receiver v3 A/B journal image."""
    if len(active) != HEADER_BYTES or len(golden) != HEADER_BYTES:
        raise ValueError("Receiver provisioning requires two complete HEADERs")
    control = config["fota"]["control"]
    storage = config["fota"]["storage"]
    body = struct.pack("<BI", config["eeprom"]["format_version"], 1)
    body += struct.pack("<BIHIIIBB", 0x0B, 0, 0, 0, 0, control["device"], control["key_version"], 0)
    body += bytes(HEADER_BYTES) + active + bytes(HEADER_BYTES)
    body += struct.pack("<III", 0, storage["golden_lba"], storage["raw_lba"]) + golden
    record = body + struct.pack("<H", binascii.crc_hqx(body, 0xFFFF))
    record += bytes([config["eeprom"]["commit_marker"]])
    return record.ljust(config["hardware"]["eeprom_bytes"], b"\xff")


def _fat_link(stream: Stream, start: int, cluster: int) -> int:
    stream.seek(start * SECTOR_BYTES + cluster * FAT_ENTRY_BYTES)
    link = stream.read(FAT_ENTRY_BYTES)
    if len(link) != FAT_ENTRY_BYTES:
        raise ValueError("short FAT chain")
    return int(struct.unpack("<I", link)[0] & 0x0FFFFFFF)


def golden_header_offset(stream: Stream, capacity: int, config: dict[str, Any]) -> int:
    """Locate an existing single-cluster GOLDEN.HDR without changing the FAT."""
    inspect_sd(stream, capacity, config)
    fat, *_ = _partition_entries(_sector(stream, 0), capacity)
    bpb = _sector(stream, fat[1])
    cluster_sectors = bpb[13]
    reserved = struct.unpack_from("<H", bpb, 14)[0]
    fat_sectors = struct.unpack_from("<I", bpb, 36)[0]
    first_data = fat[1] + reserved + bpb[16] * fat_sectors
    clusters = (
        struct.unpack_from("<I", bpb, 32)[0] - reserved - bpb[16] * fat_sectors
    ) // cluster_sectors
    cluster = struct.unpack_from("<I", bpb, 44)[0]
    visited = set()
    found: int | None = None
    while (
        FAT32_FIRST_CLUSTER <= cluster < clusters + FAT32_FIRST_CLUSTER and cluster not in visited
    ):
        visited.add(cluster)
        stream.seek((first_data + (cluster - 2) * cluster_sectors) * SECTOR_BYTES)
        directory = stream.read(cluster_sectors * SECTOR_BYTES)
        if len(directory) != cluster_sectors * SECTOR_BYTES:
            raise ValueError("short FAT root directory")
        for offset in range(0, len(directory), 32):
            entry = directory[offset : offset + 32]
            if entry[0] == 0:
                if found is None:
                    raise ValueError("missing GOLDEN.HDR; prepare canonical media first")
                return found
            if entry[:11] == GOLDEN_SHORT_NAME and not entry[11] & 0x18:
                file_cluster = (struct.unpack_from("<H", entry, 20)[0] << 16) | struct.unpack_from(
                    "<H", entry, 26
                )[0]
                if (
                    found is not None
                    or not FAT32_FIRST_CLUSTER <= file_cluster < clusters + FAT32_FIRST_CLUSTER
                    or struct.unpack_from("<I", entry, 28)[0] != HEADER_BYTES
                ):
                    raise ValueError("invalid GOLDEN.HDR extent")
                if (
                    file_cluster in visited
                    or _fat_link(stream, fat[1] + reserved, file_cluster) < FAT32_END
                ):
                    raise ValueError("GOLDEN.HDR must occupy one allocated cluster")
                found = (first_data + (file_cluster - 2) * cluster_sectors) * SECTOR_BYTES
        cluster = _fat_link(stream, fat[1] + reserved, cluster)
        if cluster >= FAT32_END and found is not None:
            return found
    raise ValueError("invalid FAT root chain or missing GOLDEN.HDR")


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


def _sector(stream: Stream, index: int) -> bytes:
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


def inspect_sd(stream: Stream, capacity: int, config: dict[str, Any]) -> int:
    """Return a validated partition-2 physical byte base."""
    fat, raw, *_ = _partition_entries(_sector(stream, 0), capacity)
    storage = config["fota"]["storage"]
    if fat[0] not in FAT32_TYPES or raw[0] != storage["raw_partition_type"]:
        msg = "partition 1 must be FAT32 and partition 2 must be the reserved raw type"
        raise ValueError(msg)
    if raw[1] != storage["raw_lba"] or raw[2] * SECTOR_BYTES != storage["extent"]:
        msg = "raw partition differs from the canonical staging and Golden layout"
        raise ValueError(msg)
    _fat32_extent(_sector(stream, fat[1]), fat[2])
    return raw[1] * SECTOR_BYTES
