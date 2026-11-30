"""In-place preparation of the Receiver's SD card to the canonical FOTA layout."""

# ruff: noqa: D102, D107

import json
from pathlib import Path

import pytest

from tools import fota_card
from tools.firmware.artifacts import CONFIG
from tools.fota_media import SECTOR_BYTES, golden_header_offset, inspect_sd
from tools.generation import protocol as fota_config

SECTORS = 262144
OLD = 0xEE
SERIAL = "42032240221092150158013400000000"


class FakeCard:
    """A card served like the on-board SD service: sectors, seek, read, write."""

    def __init__(self) -> None:
        self.data = bytearray([OLD]) * (SECTORS * SECTOR_BYTES)
        self.sectors = SECTORS
        self.position = 0
        self.writes: list[tuple[int, int]] = []

    def seek(self, offset: int, whence: int = 0) -> int:
        assert whence == 0
        self.position = offset
        return offset

    def read(self, size: int) -> bytes:
        out = bytes(self.data[self.position : self.position + size])
        self.position += size
        return out

    def write(self, data: bytes) -> int:
        self.writes.append((self.position // SECTOR_BYTES, len(data) // SECTOR_BYTES))
        self.data[self.position : self.position + len(data)] = data
        self.position += len(data)
        return len(data)

    def sync(self) -> None:
        pass


@pytest.fixture(scope="module")
def media(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The reference-built canonical image (built once)."""
    path = tmp_path_factory.mktemp("media") / "canonical.img"
    fota_card.canonical_image(path)
    return path


def test_ranges_cover_the_mbr_and_the_filesystem_metadata_only(media: Path) -> None:
    """Only the MBR and the FAT32 metadata up to GOLDEN.HDR are written; the raw slots are not."""
    config = fota_config.load(CONFIG)
    with media.open("rb") as image:
        sectors = media.stat().st_size // SECTOR_BYTES
        inspect_sd(image, sectors, config)
        header = golden_header_offset(image, sectors, config) // SECTOR_BYTES
        ranges = fota_card.media_ranges(image, sectors, config)
    assert ranges[0] == (0, 1)
    assert ranges[1][0] == 2048
    assert ranges[1][0] + ranges[1][1] == header + 1
    assert ranges[-1][0] + ranges[-1][1] <= config["fota"]["storage"]["raw_lba"]


def test_prepare_backs_up_old_sectors_and_plans_without_writing(
    media: Path, tmp_path: Path
) -> None:
    """Prepare reads and saves what will be erased, then prints a plan; the card is untouched."""
    card = FakeCard()
    plan = fota_card.prepare(card, SERIAL, media, tmp_path)
    assert card.writes == []
    assert plan["receiver_serial"] == SERIAL
    assert plan["card_sectors"] == SECTORS
    backup = tmp_path / json.loads((tmp_path / "plan.json").read_text())["backup"]
    assert set(backup.read_bytes()) == {OLD}
    assert backup.stat().st_size == sum(count for _, count in map(tuple, plan["ranges"])) * 512


def test_apply_requires_the_exact_digest(media: Path, tmp_path: Path) -> None:
    """A different approval writes nothing."""
    card = FakeCard()
    fota_card.prepare(card, SERIAL, media, tmp_path)
    with pytest.raises(PermissionError):
        fota_card.apply(card, "0" * 64, tmp_path)
    assert card.writes == []


def test_apply_writes_only_the_planned_ranges_and_yields_canonical_media(
    media: Path, tmp_path: Path
) -> None:
    """After apply the card passes the canonical checks; sectors outside the plan keep old bytes."""
    card = FakeCard()
    plan = fota_card.prepare(card, SERIAL, media, tmp_path)
    fota_card.apply(card, fota_card.plan_digest(plan), tmp_path)
    config = fota_config.load(CONFIG)
    assert inspect_sd(card, card.sectors, config) == config["fota"]["storage"]["raw_lba"] * 512
    assert golden_header_offset(card, card.sectors, config) > 0
    first_gap = card.data[SECTOR_BYTES : 2048 * SECTOR_BYTES]
    assert set(first_gap) == {OLD}
    raw = config["fota"]["storage"]["raw_lba"]
    assert set(card.data[raw * SECTOR_BYTES : (raw + 416) * SECTOR_BYTES]) == {OLD}


def test_apply_refuses_a_card_that_changed_since_prepare(media: Path, tmp_path: Path) -> None:
    """The MBR seen at prepare time must still be there."""
    card = FakeCard()
    plan = fota_card.prepare(card, SERIAL, media, tmp_path)
    card.data[0] = 0x01
    with pytest.raises(ValueError, match="changed"):
        fota_card.apply(card, fota_card.plan_digest(plan), tmp_path)
    assert card.writes == []
