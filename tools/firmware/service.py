"""Prepare a firmware image from an Intel HEX file; no hardware, no CLI."""

from pathlib import Path

from tools.core.errors import FirmwareError
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.firmware.domain import FirmwareImage, FirmwareTarget


def prepare_firmware(source: Path, target: FirmwareTarget) -> FirmwareImage:
    """Parse, bound-check and normalise ``source`` for ``target`` or raise FirmwareError."""
    try:
        text = source.read_text(encoding="ascii")
    except UnicodeDecodeError as exc:
        msg = "Intel HEX must be ASCII"
        raise FirmwareError(msg) from exc
    memory = parse_intel_hex(text)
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
