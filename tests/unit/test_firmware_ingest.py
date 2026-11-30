"""External HEX and BIN firmware is validated into one typed image without relocation."""

import binascii
import hashlib
import io
from pathlib import Path

import pytest

from tests.fixtures import hexbuilder
from tools.contract.loader import load_contract
from tools.core.errors import FirmwareError
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata
from tools.firmware.service import validate

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = load_contract(ROOT)
START = 0x6000
PAYLOAD = bytes(range(1, 251)) * 3


def _hex(payload: bytes = PAYLOAD, start: int = START) -> bytes:
    memory = {start + index: value for index, value in enumerate(payload)}
    return hexbuilder.image(memory).encode("ascii")


def _meta(
    form: FirmwareFormat = FirmwareFormat.HEX,
    version: int = 2,
    mcu: str = "AVR128DA28",
    base: int | None = None,
) -> FirmwareMetadata:
    return FirmwareMetadata(version=version, format=form, mcu=mcu, base_address=base)


def test_hex_bytes_stream_and_path_agree(tmp_path: Path) -> None:
    """The same HEX reaches the same image whatever carries it."""
    data = _hex()
    path = tmp_path / "app.hex"
    path.write_bytes(data)
    from_bytes = validate(data, _meta(), CONTRACT)
    assert validate(io.BytesIO(data), _meta(), CONTRACT) == from_bytes
    assert validate(path, _meta(), CONTRACT) == from_bytes
    assert from_bytes.image.payload == PAYLOAD
    assert from_bytes.image.sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert from_bytes.image.crc32 == binascii.crc32(PAYLOAD)


def test_bin_equals_hex_image() -> None:
    """A BIN at the application origin is the same image as its HEX."""
    binary = validate(PAYLOAD, _meta(FirmwareFormat.BIN, base=START), CONTRACT)
    assert binary.image == validate(_hex(), _meta(), CONTRACT).image


def test_bin_without_base_is_rejected() -> None:
    """A BIN carries no address, so the base must be stated."""
    with pytest.raises(FirmwareError, match="base"):
        validate(PAYLOAD, _meta(FirmwareFormat.BIN), CONTRACT)


def test_bin_wrong_base_rejected() -> None:
    """A BIN based elsewhere is never relocated."""
    with pytest.raises(FirmwareError, match="origin"):
        validate(PAYLOAD, _meta(FirmwareFormat.BIN, base=START + 512), CONTRACT)


def test_hex_overlapping_boot_rejected() -> None:
    """A HEX that reaches into BOOT is never relocated."""
    with pytest.raises(FirmwareError, match="bootloader"):
        validate(_hex(start=0x5E00), _meta(), CONTRACT)


def test_bad_checksum_rejected() -> None:
    """One flipped checksum digit fails the whole image."""
    text = _hex().decode("ascii").splitlines()
    text[0] = text[0][:-1] + ("0" if text[0][-1] != "0" else "1")
    with pytest.raises(FirmwareError):
        validate("\n".join(text).encode("ascii"), _meta(), CONTRACT)


def test_receiver_capacity_bound_rejected() -> None:
    """An image larger than the Receiver application window is rejected."""
    with pytest.raises(FirmwareError, match="outside the application region"):
        validate(
            bytes(CONTRACT.receiver.app_region.size + 1),
            _meta(FirmwareFormat.BIN, base=START),
            CONTRACT,
        )


def test_wrong_mcu_rejected() -> None:
    """Firmware for another part is refused."""
    with pytest.raises(FirmwareError, match="mcu"):
        validate(_hex(), _meta(mcu="ATmega328P"), CONTRACT)


@pytest.mark.parametrize("version", [0, -1, 2**32])
def test_version_out_of_range_rejected(version: int) -> None:
    """Versions are unsigned 32-bit and non-zero; zero is the Golden image."""
    with pytest.raises(FirmwareError, match="version"):
        validate(_hex(), _meta(version=version), CONTRACT)


def test_oversized_source_rejected_before_parsing() -> None:
    """Hostile input is bounded before it is parsed."""
    with pytest.raises(FirmwareError, match="size"):
        validate(io.BytesIO(b"\n" * (CONTRACT.geometry.flash_bytes * 4)), _meta(), CONTRACT)
