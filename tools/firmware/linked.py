"""Verify a linked ELF against the contract's Flash regions; reads objdump, never the device."""

import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from tools.contract.schema import Contract
from tools.core.errors import FirmwareError
from tools.firmware.adapters.avr_elf import (
    TEXT_SECTION,
    LoadRange,
    check_vectors,
    interrupt_contract,
    parse_loads,
    validate_loads,
)

IMAGE_SECTION = ".fota_image"


class Target(StrEnum):
    """The three firmware images and the PlatformIO environments that build them."""

    SENDER = "sender"
    RECEIVER = "receiver"
    RECEIVER_BOOT = "receiver_boot"


@dataclass(frozen=True)
class LinkedImage:
    """Flash loads and bytes of one linked image after every contract check passed."""

    loads: list[LoadRange]
    memory: dict[int, int]
    start: int
    end: int


def region(contract: Contract, target: Target) -> tuple[int, int]:
    """Return the Flash window this image may load into."""
    if target is Target.RECEIVER_BOOT:
        boot = contract.receiver.boot_region
        if boot is None:
            msg = "contract has no Receiver bootloader region"
            raise FirmwareError(msg)
        return boot.start, boot.end
    if target is Target.RECEIVER:
        app = contract.receiver.app_region
        return app.start, app.end
    source = contract.gateway.image_source
    if source is None:
        msg = "contract has no Sender embedded-image window"
        raise FirmwareError(msg)
    return contract.gateway.app_region.start, source.end


def _objdump(elf: Path, option: str, command: str) -> str:
    return subprocess.check_output([command, option, str(elf)], text=True)  # noqa: S603


def inspect_elf(elf: Path, objdump: str, target: Target, contract: Contract) -> LinkedImage:
    """Validate Flash loads, interrupt vectors and the interrupt-table handoff."""
    start, end = region(contract, target)
    page = contract.geometry.page_bytes
    loads = parse_loads(_objdump(elf, "-h", objdump))
    memory = validate_loads(loads, elf.read_bytes(), start, end, page)
    text = next(load for load in loads if load.name == TEXT_SECTION)
    disassembly = _objdump(elf, "-d", objdump)
    reset = check_vectors(disassembly, memory, start, text.end)
    if target is not Target.SENDER:
        interrupt_contract(
            disassembly,
            reset,
            contract.receiver.app_region.start,
            boot=target is Target.RECEIVER_BOOT,
        )
    return LinkedImage(loads, memory, start, end)
