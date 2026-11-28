"""One strict Intel HEX pipeline turns a firmware file into a typed immutable image."""

import binascii
import hashlib
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.fixtures import hexbuilder
from tools.contract.loader import load_contract
from tools.core.errors import FirmwareError
from tools.core.identity import DeviceRole
from tools.firmware.domain import FirmwareTarget
from tools.firmware.service import prepare_firmware

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = load_contract(ROOT)
RECEIVER = FirmwareTarget.for_role(CONTRACT, DeviceRole.RECEIVER)
GATEWAY = FirmwareTarget.for_role(CONTRACT, DeviceRole.GATEWAY)
START = 0x6000
PAGE = 512


def _file(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "firmware.hex"
    path.write_text(text)
    return path


def _span(start: int, size: int, fill: int = 0xAB) -> dict[int, int]:
    return {start + i: fill for i in range(size)}


def test_valid_hex(tmp_path: Path) -> None:
    """A linked application becomes an image with digest, CRC32 and page count."""
    memory = _span(START, 700)
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)
    payload = bytes(700 * [0xAB])
    assert image.payload == payload
    assert (image.start, image.end, image.size) == (START, START + 700, 700)
    assert image.sha256 == hashlib.sha256(payload).hexdigest()
    assert image.crc32 == binascii.crc32(payload)
    assert image.page_count == 2


def test_target_capacities_come_from_the_contract() -> None:
    """Receiver and Gateway windows differ and are not literals."""
    assert RECEIVER.capacity == 106496
    assert GATEWAY.capacity == 78848
    assert RECEIVER.region.start == START


def test_bad_checksum(tmp_path: Path) -> None:
    """A single wrong checksum rejects the whole file."""
    text = hexbuilder.image(_span(START, 16))
    lines = text.splitlines()
    lines[1] = lines[1][:-2] + ("00" if lines[1][-2:] != "00" else "01")
    with pytest.raises(FirmwareError, match="checksum"):
        prepare_firmware(_file(tmp_path, "\n".join(lines) + "\n"), RECEIVER)


def test_bad_length(tmp_path: Path) -> None:
    """A record whose byte count disagrees with its payload is rejected."""
    body = bytes([5, 0x60, 0x00, 0, 1, 2])
    line = ":" + (body + bytes([(-sum(body)) & 0xFF])).hex().upper()
    with pytest.raises(FirmwareError, match="length"):
        prepare_firmware(_file(tmp_path, line + "\n" + hexbuilder.eof() + "\n"), RECEIVER)


def test_missing_eof(tmp_path: Path) -> None:
    """A file without an EOF record is truncated."""
    text = "\n".join(hexbuilder.image(_span(START, 16)).splitlines()[:-1]) + "\n"
    with pytest.raises(FirmwareError, match="EOF"):
        prepare_firmware(_file(tmp_path, text), RECEIVER)


def test_data_after_eof(tmp_path: Path) -> None:
    """Records after EOF are rejected."""
    text = hexbuilder.image(_span(START, 16)) + hexbuilder.record(0, 0, b"\x01") + "\n"
    with pytest.raises(FirmwareError, match="record"):
        prepare_firmware(_file(tmp_path, text), RECEIVER)


def test_empty_image(tmp_path: Path) -> None:
    """A file with only EOF carries no firmware."""
    with pytest.raises(FirmwareError, match="empty"):
        prepare_firmware(_file(tmp_path, hexbuilder.eof() + "\n"), RECEIVER)


def test_extended_linear(tmp_path: Path) -> None:
    """Addresses above 64 KiB use extended linear records."""
    memory = _span(START, 0x20000 - START)
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)
    assert image.end == 0x20000


def test_extended_segment(tmp_path: Path) -> None:
    """Segment-addressed records decode to the same absolute addresses."""
    memory = {a: 0xCD for a in range(0x10000, 0x18000)} | {START: 0x11}
    linear = prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)
    segment = prepare_firmware(_file(tmp_path, hexbuilder.image(memory, segment=True)), RECEIVER)
    assert segment.payload == linear.payload


def test_conflicting_overlap(tmp_path: Path) -> None:
    """Two records giving different bytes for one address are ambiguous."""
    lines = [
        hexbuilder.record(0, 4, b"\x00\x00"),
        hexbuilder.record(0x6000, 0, b"\x01"),
        hexbuilder.record(0x6000, 0, b"\x02"),
        hexbuilder.eof(),
    ]
    text = "\n".join(lines) + "\n"
    with pytest.raises(FirmwareError, match="conflicting"):
        prepare_firmware(_file(tmp_path, text), RECEIVER)


def test_boot_overlap(tmp_path: Path) -> None:
    """An image that reaches into the bootloader is rejected."""
    memory = _span(0x5E00, 0x400)
    with pytest.raises(FirmwareError, match="bootloader"):
        prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)


def test_legacy_origin_rejected(tmp_path: Path) -> None:
    """An image linked for the old 0x5800 origin is rejected, not relocated."""
    memory = _span(0x5800, 2000)
    with pytest.raises(FirmwareError, match="origin"):
        prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)


def test_origin_above_application_start_rejected(tmp_path: Path) -> None:
    """Firmware must start exactly at the application origin."""
    with pytest.raises(FirmwareError, match="origin"):
        prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START + 2, 16))), RECEIVER)


def test_max_app_boundary_accepted(tmp_path: Path) -> None:
    """A full 104 KiB image is the largest accepted Receiver application."""
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START, 106496))), RECEIVER)
    assert image.size == 106496


def test_far_address_rejected_without_allocation(tmp_path: Path) -> None:
    """A stray byte far above Flash must be rejected before any gap is expanded."""
    memory = {START: 1, 0xFFFFF0: 2}
    with pytest.raises(FirmwareError, match="outside"):
        prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)


def test_sparse_gap_filled_ff(tmp_path: Path) -> None:
    """Gaps between records become the erased byte."""
    memory = {START: 1, START + 5: 2}
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(memory)), RECEIVER)
    assert image.payload == bytes([1, 255, 255, 255, 255, 2])


def test_exact_page_aligned(tmp_path: Path) -> None:
    """A page-multiple image gets no padding."""
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START, PAGE * 3))), RECEIVER)
    assert len(image.programming_bytes) == PAGE * 3
    assert image.page_count == 3


def test_partial_final_page(tmp_path: Path) -> None:
    """Page padding goes only into programming bytes, never into the payload."""
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START, PAGE + 1))), RECEIVER)
    assert image.size == PAGE + 1
    assert len(image.programming_bytes) == PAGE * 2
    assert image.programming_bytes[PAGE + 1 :] == b"\xff" * (PAGE - 1)
    assert image.programming_bytes[: image.size] == image.payload


def test_gateway_capacity_exceeded(tmp_path: Path) -> None:
    """A Receiver-sized image can exceed what the Gateway window can carry."""
    path = _file(tmp_path, hexbuilder.image(_span(START, 78849)))
    assert prepare_firmware(path, RECEIVER).size == 78849
    with pytest.raises(FirmwareError, match="capacity"):
        prepare_firmware(path, GATEWAY)
    ok = _file(tmp_path, hexbuilder.image(_span(START, 78848)))
    assert prepare_firmware(ok, GATEWAY).size == 78848


def test_over_receiver_capacity(tmp_path: Path) -> None:
    """One byte past the application window is rejected as outside Flash window."""
    with pytest.raises(FirmwareError, match=r"outside|capacity"):
        prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START, 106497))), RECEIVER)


def test_region_bytes_pads_with_erased_value(tmp_path: Path) -> None:
    """Full-region readback form is the payload plus erased bytes to region size."""
    image = prepare_firmware(_file(tmp_path, hexbuilder.image(_span(START, 10))), RECEIVER)
    region = image.region_bytes(RECEIVER.region)
    assert len(region) == RECEIVER.region.size
    assert region[:10] == image.payload
    assert set(region[10:]) == {0xFF}


@settings(max_examples=40, deadline=None)
@given(
    st.dictionaries(st.integers(0, 4000), st.integers(0, 254), min_size=1, max_size=40),
)
def test_normalization_matches_independent_reference(memory: dict[int, int]) -> None:
    """Payload equals bytes(get(a, 0xFF)) over [origin, max]; padding is page aligned."""
    absolute = {START + a: v for a, v in memory.items()} | {START: 7}
    with tempfile.TemporaryDirectory() as directory:
        image = prepare_firmware(_file(Path(directory), hexbuilder.image(absolute)), RECEIVER)
    top = max(absolute)
    expected = bytes(absolute.get(a, 0xFF) for a in range(START, top + 1))
    assert image.payload == expected
    assert len(image.programming_bytes) % PAGE == 0
