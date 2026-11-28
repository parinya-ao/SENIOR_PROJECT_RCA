"""Offline checks for shared SD partition geometry and image authentication."""

import io
import struct

import pytest

from tools.config.fota_artifacts import CONFIG
from tools.config.fota_config import load
from tools.fota_media import image_header, inspect_sd, receiver_eeprom

KEY = bytes(range(32))


def test_header_matches_independent_hmac_vector() -> None:
    """Pin the <BIII wire prefix and exclude session ID from the image HMAC."""
    tag = bytes.fromhex("5c2215e6029ba276de0c4f3897aca1af75ff2784227e66edaae03db06969aabb")
    header = image_header(b"hello world", KEY, 3)
    assert header[:6] == b"\x01\x01\x01\x00\x00\x00"
    assert header[18:50] == tag


def sample_card(raw_count: int = 416) -> io.BytesIO:
    """Return the MBR and BPB of a 512-byte-sector card."""
    media = bytearray(1024)
    struct.pack_into("<B3xII", media, 450, 0x0C, 1, 129023)
    struct.pack_into("<B3xII", media, 466, 0xDA, 129024, raw_count)
    media[510:512] = media[1022:1024] = b"\x55\xaa"
    struct.pack_into("<HBHB", media, 523, 512, 1, 32, 2)
    struct.pack_into("<II", media, 544, 129023, 1000)
    struct.pack_into("<I", media, 556, 2)
    return io.BytesIO(media)


def test_card_layout_resolves_absolute_offsets() -> None:
    """Prove exact offsets and reject an undersized raw partition."""
    assert inspect_sd(sample_card(), 131072, load(CONFIG)) == 129024 * 512
    with pytest.raises(ValueError, match="raw"):
        inspect_sd(sample_card(415), 131072, load(CONFIG))


def test_receiver_provisioning_uses_v3_offsets_and_commit() -> None:
    """Provision explicit v3 bytes with an erased alternate slot and tail."""
    config = load(CONFIG)
    active = image_header(b"active", KEY, 1)
    golden = image_header(b"golden", KEY, 0)
    data = receiver_eeprom(active, golden, config)
    assert len(data) == 512
    assert data[:5] == b"\x03\x01\x00\x00\x00"
    assert data[78:130] == active
    assert data[194:246] == golden
    assert data[246:248] == struct.pack("<H", __import__("binascii").crc_hqx(data[:246], 0xFFFF))
    assert data[248] == 0xA5
    assert data[249:] == b"\xff" * 263
