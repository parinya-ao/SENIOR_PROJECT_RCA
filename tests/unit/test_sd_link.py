"""The Receiver's SD card as a seekable byte stream, through the on-board sector service."""

# ruff: noqa: D102, D107

import zlib
from collections.abc import Callable

import pytest

from tools.adapters.sd_link import SECTOR, RemoteSd, SdLinkError

BUFFER = 0x2400


class FakeFirmware:
    """Python model of lab/sd_lab/src/sd_link.h: same frames, same replies."""

    def __init__(self, sectors: int = 32) -> None:
        self.card = bytearray(bytes((i * 7) & 0xFF for i in range(sectors * SECTOR)))
        self.sectors = sectors
        self.buffer = bytearray(SECTOR)
        self.window = (0, 0)
        self.lines: list[bytes] = []
        self.frames: list[str] = []
        self.corrupt_read = False
        self.error: str | None = None
        self.stale = [b"SD ERROR init\n"]

    def put(self, data: bytes, timeout: float = 5.0) -> None:
        frame = data.decode().strip()
        self.frames.append(frame)
        kind, *fields = frame.split()
        if self.error:
            self.lines.append(f"SD ERROR {self.error}\n".encode())
        elif kind == "@S":
            self.lines.append(f"SD READY {self.sectors:08X} {BUFFER:04X}\n".encode())
        elif kind == "@R":
            lba = int(fields[0], 16)
            self.buffer[:] = self.card[lba * SECTOR : (lba + 1) * SECTOR]
            crc = zlib.crc32(bytes(self.buffer)) ^ (1 if self.corrupt_read else 0)
            self.lines.append(f"SD R {lba:08X} {crc:08X}\n".encode())
        elif kind == "@A":
            self.window = (int(fields[0], 16), int(fields[1], 16))
            self.lines.append(f"SD ARMED {fields[0]} {fields[1]}\n".encode())
        elif kind == "@W":
            lba, crc = int(fields[0], 16), int(fields[1], 16)
            start, count = self.window
            if zlib.crc32(bytes(self.buffer)) != crc:
                self.lines.append(b"SD ERROR crc\n")
            elif not start <= lba < start + count:
                self.lines.append(b"SD ERROR window\n")
            else:
                self.card[lba * SECTOR : (lba + 1) * SECTOR] = self.buffer
                self.lines.append(f"SD W {lba:08X} {crc:08X}\n".encode())

    def get(self) -> bytes:
        if self.stale:
            return self.stale.pop(0)
        return self.lines.pop(0) if self.lines else b""

    def read_memory(self, address: int, length: int) -> bytes:
        assert address == BUFFER
        return bytes(self.buffer[:length])

    def write_memory(self, address: int, data: bytes) -> None:
        assert address == BUFFER
        self.buffer[: len(data)] = data


def _card(firmware: FakeFirmware | None = None) -> tuple[RemoteSd, FakeFirmware]:
    firmware = firmware or FakeFirmware()
    return RemoteSd(firmware), firmware


def test_open_reports_capacity_and_skips_stale_lines() -> None:
    """Lines left from boot are drained; capacity comes from a fresh status frame."""
    card, firmware = _card()
    assert card.sectors == firmware.sectors
    assert firmware.frames == ["@S"]


def test_late_boot_announcement_is_not_mistaken_for_a_reply() -> None:
    """A READY line that shows up after the status reply is skipped by later requests."""
    card, firmware = _card()
    firmware.lines.append(f"SD READY {firmware.sectors:08X} {BUFFER:04X}\n".encode())
    assert card.read(4) == bytes(firmware.card[:4])


def test_read_spans_sectors_and_matches_the_card() -> None:
    """Reads at any offset return the card bytes, every sector checked by CRC."""
    card, firmware = _card()
    card.seek(SECTOR - 4)
    assert card.read(SECTOR + 8) == bytes(firmware.card[SECTOR - 4 : 2 * SECTOR + 4])
    assert card.tell() == 2 * SECTOR + 4


def test_corrupt_transfer_is_an_error() -> None:
    """A buffer whose CRC differs from the firmware's is never returned."""
    firmware = FakeFirmware()
    firmware.corrupt_read = True
    card, _ = _card(firmware)
    with pytest.raises(SdLinkError, match="CRC"):
        card.read(16)


def test_aligned_write_arms_a_window_and_stores_the_sectors() -> None:
    """Whole sectors are written inside a window armed for exactly those sectors."""
    card, firmware = _card()
    data = bytes([0xAB]) * (2 * SECTOR)
    card.seek(3 * SECTOR)
    assert card.write(data) == len(data)
    assert firmware.card[3 * SECTOR : 5 * SECTOR] == data
    assert "@A 00000003 00000002" in firmware.frames


def test_partial_write_keeps_the_rest_of_the_sector() -> None:
    """A short write patches its sector and leaves neighbouring bytes alone."""
    card, firmware = _card()
    before = bytes(firmware.card[SECTOR : 2 * SECTOR])
    card.seek(SECTOR + 10)
    card.write(b"HEADER")
    after = bytes(firmware.card[SECTOR : 2 * SECTOR])
    assert after[10:16] == b"HEADER"
    assert after[:10] == before[:10]
    assert after[16:] == before[16:]


def test_firmware_error_lines_raise() -> None:
    """Any SD ERROR reply stops the operation with its reason."""
    firmware = FakeFirmware()
    card, _ = _card(firmware)
    firmware.error = "read"
    with pytest.raises(SdLinkError, match="read"):
        card.read(1)


def test_uninitialised_card_reports_the_boot_error() -> None:
    """Zero capacity means the card never came up; the boot reason is kept."""
    firmware = FakeFirmware(sectors=0)
    with pytest.raises(SdLinkError, match="init"):
        RemoteSd(firmware)


def test_write_beyond_the_card_is_refused_before_sending() -> None:
    """Out-of-range writes never reach the firmware."""
    card, firmware = _card()
    card.seek(firmware.sectors * SECTOR)
    with pytest.raises(SdLinkError, match="beyond"):
        card.write(b"x")
    assert not any(frame.startswith("@W") for frame in firmware.frames)


Opener = Callable[[], RemoteSd]
