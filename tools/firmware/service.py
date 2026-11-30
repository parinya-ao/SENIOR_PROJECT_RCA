"""Validate firmware from Intel HEX or raw binary; no hardware, no CLI."""

from pathlib import Path
from typing import BinaryIO

from tools.contract.schema import Contract
from tools.core.errors import FirmwareError
from tools.core.identity import DeviceRole
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.firmware.domain import (
    FirmwareFormat,
    FirmwareImage,
    FirmwareMetadata,
    FirmwareTarget,
    ValidatedFirmware,
)

HEX_EXPANSION = 3
HEX_SLACK = 4096
MAX_VERSION = 0xFFFFFFFF


def _image(memory: dict[int, int], target: FirmwareTarget) -> FirmwareImage:
    if not memory:
        msg = "empty firmware image"
        raise FirmwareError(msg)
    low, high = min(memory), max(memory)
    start = target.region.start
    if low < start and target.boot_region is not None and low < target.boot_region.end:
        msg = f"image origin 0x{low:X} overlaps the bootloader; application origin is 0x{start:X}"
        raise FirmwareError(msg)
    if low != start:
        msg = f"image origin 0x{low:X} must equal application origin 0x{start:X}"
        raise FirmwareError(msg)
    if high >= target.region.end:
        msg = f"image byte 0x{high:X} is outside the application region"
        raise FirmwareError(msg)
    size = high - start + 1
    if size > target.capacity:
        msg = f"image of {size} bytes exceeds {target.role} capacity {target.capacity}"
        raise FirmwareError(msg)
    erased = target.geometry.erased_byte
    payload = bytes(memory.get(address, erased) for address in range(start, high + 1))
    return FirmwareImage(start, payload, target.geometry)


def _hex_memory(data: bytes) -> dict[int, int]:
    try:
        return parse_intel_hex(data.decode("ascii"))
    except UnicodeDecodeError as exc:
        msg = "Intel HEX must be ASCII"
        raise FirmwareError(msg) from exc


def prepare_firmware(source: Path, target: FirmwareTarget) -> FirmwareImage:
    """Parse, bound-check and normalise ``source`` for ``target`` or raise FirmwareError."""
    return _image(_hex_memory(source.read_bytes()), target)


def _read(source: bytes | BinaryIO | Path, limit: int) -> bytes:
    if isinstance(source, Path):
        with source.open("rb") as stream:
            data = stream.read(limit + 1)
    elif isinstance(source, bytes):
        data = source[: limit + 1]
    else:
        data = source.read(limit + 1)
    if len(data) > limit:
        msg = f"firmware source size exceeds {limit} bytes"
        raise FirmwareError(msg)
    return data


def contract_mcu(contract: Contract) -> str | None:
    """Return the MCU model the contract targets."""
    mcu = contract.raw_constraint["mcu"]
    model = mcu["model"] if isinstance(mcu, dict) else None
    return model if isinstance(model, str) else None


def _check_metadata(metadata: FirmwareMetadata, contract: Contract) -> None:
    expected = contract_mcu(contract)
    if metadata.mcu != expected:
        msg = f"firmware mcu {metadata.mcu} is not {expected}"
        raise FirmwareError(msg)
    if not 0 < metadata.version <= MAX_VERSION:
        msg = f"firmware version {metadata.version} is outside 1..{MAX_VERSION}"
        raise FirmwareError(msg)


def _memory(data: bytes, metadata: FirmwareMetadata) -> dict[int, int]:
    if metadata.format is FirmwareFormat.HEX:
        return _hex_memory(data)
    if metadata.base_address is None:
        msg = "a binary image requires its base address"
        raise FirmwareError(msg)
    return {metadata.base_address + offset: value for offset, value in enumerate(data)}


def validate(
    source: bytes | BinaryIO | Path, metadata: FirmwareMetadata, contract: Contract
) -> ValidatedFirmware:
    """Check metadata, format, origin and both Receiver and Gateway capacity; never relocate."""
    _check_metadata(metadata, contract)
    flash = contract.geometry.flash_bytes
    limit = flash * HEX_EXPANSION + HEX_SLACK if metadata.format is FirmwareFormat.HEX else flash
    memory = _memory(_read(source, limit), metadata)
    _image(memory, FirmwareTarget.for_role(contract, DeviceRole.RECEIVER))
    gateway = _image(memory, FirmwareTarget.for_role(contract, DeviceRole.GATEWAY))
    return ValidatedFirmware(gateway, metadata)


def validate_receiver(
    source: Path, metadata: FirmwareMetadata, contract: Contract
) -> ValidatedFirmware:
    """Validate a streamed HEX image against the Receiver application capacity."""
    _check_metadata(metadata, contract)
    limit = contract.geometry.flash_bytes * HEX_EXPANSION + HEX_SLACK
    target = FirmwareTarget.for_role(contract, DeviceRole.RECEIVER)
    return ValidatedFirmware(_image(_hex_memory(_read(source, limit)), target), metadata)
