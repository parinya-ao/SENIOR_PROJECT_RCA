"""SD provisioning writes the Golden slot and GOLDEN.HDR through the Receiver's own card."""

# ruff: noqa: D102, D107

from pathlib import Path

import pytest

from tools import fota_card, fota_hil
from tools.firmware.artifacts import CONFIG
from tools.fota_media import SECTOR_BYTES, inspect_sd
from tools.generation import protocol as fota_config

HEADER_BYTES = 52


class MemoryCard:
    """The on-board card as the SD service serves it: seek, read, write, sync."""

    def __init__(self, image: bytes) -> None:
        self.data = bytearray(image)
        self.sectors = len(image) // SECTOR_BYTES
        self.position = 0
        self.writes: list[tuple[int, int]] = []
        self.synced = False

    def seek(self, offset: int, whence: int = 0) -> int:
        assert whence == 0
        self.position = offset
        return offset

    def read(self, size: int) -> bytes:
        out = bytes(self.data[self.position : self.position + size])
        self.position += size
        return out

    def write(self, data: bytes) -> int:
        self.writes.append((self.position, len(data)))
        self.data[self.position : self.position + len(data)] = data
        self.position += len(data)
        return len(data)

    def sync(self) -> None:
        self.synced = True


@pytest.fixture(scope="module")
def image(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """The reference-built canonical card image (built once)."""
    path = tmp_path_factory.mktemp("media") / "canonical.img"
    fota_card.canonical_image(path)
    return path.read_bytes()


def _desired() -> list[bytes]:
    golden = bytes(range(256)) * 12
    return [golden + b"\xff" * (-len(golden) % SECTOR_BYTES), bytes([0xA5]) * HEADER_BYTES]


def test_plan_names_the_golden_slot_and_header_without_writing(image: bytes) -> None:
    """The plan names the Golden slot and header ranges and writes nothing."""
    card = MemoryCard(image)
    config = fota_config.load(CONFIG)
    rows = fota_hil.provision_sd_plan(card, config, _desired())
    base = inspect_sd(card, card.sectors, config)
    assert rows[0]["start"] == base + config["fota"]["storage"]["golden_base_offset"]
    assert rows[0]["end"] - rows[0]["start"] == len(_desired()[0])
    assert rows[1]["end"] - rows[1]["start"] == HEADER_BYTES
    assert card.writes == []


def test_apply_writes_only_the_planned_ranges_and_reads_them_back(image: bytes) -> None:
    """Only the planned ranges are written, then read back and synced."""
    card = MemoryCard(image)
    config = fota_config.load(CONFIG)
    desired = _desired()
    rows = fota_hil.provision_sd_plan(card, config, desired)
    fota_hil.provision_sd_apply(card, config, rows, desired)
    for row, data in zip(rows, desired, strict=True):
        assert bytes(card.data[row["start"] : row["end"]]) == data
    assert all(
        any(row["start"] <= start and start + size <= row["end"] for row in rows)
        for start, size in card.writes
    )
    assert card.synced


def test_apply_refuses_when_the_approved_old_bytes_changed(image: bytes) -> None:
    """A change to the approved old bytes blocks every write."""
    card = MemoryCard(image)
    config = fota_config.load(CONFIG)
    desired = _desired()
    rows = fota_hil.provision_sd_plan(card, config, desired)
    card.data[rows[0]["start"]] ^= 0xFF
    with pytest.raises(ValueError, match="approved old bytes changed"):
        fota_hil.provision_sd_apply(card, config, rows, desired)
    assert card.writes == []


def test_plan_blocks_a_card_that_is_not_canonical() -> None:
    """A card without the canonical layout is refused."""
    card = MemoryCard(bytes(64 * SECTOR_BYTES))
    with pytest.raises(PermissionError, match="SD preflight blocked"):
        fota_hil.provision_sd_plan(card, fota_config.load(CONFIG), _desired())


def test_no_pc_block_device_path_remains() -> None:
    """The PC block-device path is gone."""
    source = Path(fota_hil.__file__).read_text()
    assert "BLKGETSIZE64" not in source
    assert "--sd-device" not in source
