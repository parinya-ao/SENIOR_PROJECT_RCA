"""AVR vector-table and ELF/HEX equivalence checks; pure functions over bytes and text."""

import re
from dataclasses import dataclass

from tools.core.errors import FirmwareError

AVR_VECTORS = 41
VECTOR_BYTES = 4
RJMP_MASK = 0xF000
RJMP_OPCODE = 0xC000
RJMP_OFFSET_MASK = 0x0FFF
RJMP_SIGN_BIT = 0x0800
JMP_MASK = 0xFE0E
JMP_OPCODE = 0x940C


def reset_target(entry: bytes, base: int) -> int:
    """Decode the first AVR RJMP/JMP instruction into its byte address."""
    if len(entry) != VECTOR_BYTES:
        msg = "reset vector must contain four bytes"
        raise FirmwareError(msg)
    word = int.from_bytes(entry[:2], "little")
    if word & RJMP_MASK == RJMP_OPCODE:
        offset = word & RJMP_OFFSET_MASK
        if offset & RJMP_SIGN_BIT:
            offset -= RJMP_OFFSET_MASK + 1
        return base + 2 + 2 * offset
    if word & JMP_MASK == JMP_OPCODE:
        return 2 * (
            ((word & 0x1F0) << 13) | ((word & 1) << 16) | int.from_bytes(entry[2:], "little")
        )
    msg = "reset is not an AVR RJMP/JMP instruction"
    raise FirmwareError(msg)


def check_vectors(disassembly: str, memory: dict[int, int], origin: int, text_end: int) -> int:
    """Check every vector lands inside .text after the table; return the reset target."""
    marker = re.search(r"^([0-9a-f]+) <__vectors>:", disassembly, re.MULTILINE)
    if marker is None or int(marker[1], 16) != origin:
        msg = "ELF interrupt vector origin disagrees with configured Flash origin"
        raise FirmwareError(msg)
    for index in range(AVR_VECTORS):
        address = origin + index * VECTOR_BYTES
        target = reset_target(
            bytes(memory[address + byte] for byte in range(VECTOR_BYTES)), address
        )
        if not origin + AVR_VECTORS * VECTOR_BYTES <= target < text_end or target % 2:
            msg = f"interrupt vector {index} targets 0x{target:X} outside .text"
            raise FirmwareError(msg)
    return reset_target(bytes(memory[origin + byte] for byte in range(VECTOR_BYTES)), origin)


def require_equal(elf: dict[int, int], hex_memory: dict[int, int]) -> None:
    """Fail at the first address where the ELF and HEX disagree over the ELF's span."""
    for address in sorted(elf):
        if hex_memory.get(address) != elf[address]:
            msg = f"ELF and HEX differ at 0x{address:X}"
            raise FirmwareError(msg)


TEXT_SECTION = ".text"
ERASED = 0xFF
SECTION = re.compile(
    r"^\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)[^\n]*\n"
    r"[^\n]*\bLOAD\b",
    re.MULTILINE,
)
# IVSEL write: load the CCP key 0xD8, the value, then OUT CCP and STS CPUINT.CTRLA.
CCP_WRITE = (
    r"ldi\s+(r\d+), 0xD8[^\n]*\n"
    r"[^\n]*ldi\s+(r\d+), 0x{value:02X}[^\n]*\n"
    r"[^\n]*out\s+0x34, \1[^\n]*\n"
    r"[^\n]*sts\s+0x0110, \2\b"
)
IVSEL_BOOT = 0x40
# RSTCTRL.SWRR store; shortcut: matches only a direct STS in the startup slice, so a reset hidden
# behind a non-inlined call is missed -- upgrade if init_reset_flags() is ever moved out of line.
SOFTWARE_RESET = r"sts\s+0x0041,"


@dataclass(frozen=True)
class LoadRange:
    """One ELF section with initialized bytes loaded into Flash."""

    name: str
    start: int
    size: int
    offset: int

    @property
    def end(self) -> int:
        """Return the exclusive load end."""
        return self.start + self.size


def parse_loads(headers: str) -> list[LoadRange]:
    """Extract non-empty LOAD sections from ``objdump -h`` output."""
    return [
        LoadRange(name, int(lma, 16), int(size, 16), int(offset, 16))
        for name, size, _vma, lma, offset in SECTION.findall(headers)
        if int(size, 16)
    ]


def validate_loads(
    loads: list[LoadRange], elf: bytes, start: int, end: int, page: int
) -> dict[int, int]:
    """Check every LMA, file slice and page-rounded write against its region."""
    text = next((section for section in loads if section.name == TEXT_SECTION), None)
    if text is None or text.start != start or start % page:
        msg = f"missing .text at 0x{start:X} or unaligned origin"
        raise FirmwareError(msg)
    memory: dict[int, int] = {}
    for load in sorted(loads, key=lambda section: section.start):
        page_end = ((load.end + page - 1) // page) * page
        if load.start < start or page_end > end or load.offset + load.size > len(elf):
            msg = f"{load.name} outside approved Flash range or ELF bounds"
            raise FirmwareError(msg)
        for address in range(load.start, load.end):
            if address in memory:
                msg = f"overlapping ELF load sections at 0x{address:X}"
                raise FirmwareError(msg)
            memory[address] = elf[load.offset + address - load.start]
    return memory


def image_bytes(memory: dict[int, int], start: int, page: int) -> tuple[bytes, bytes]:
    """Expand sparse bytes and derive the separately padded programming image."""
    end = max(memory) + 1
    binary = bytes(memory.get(address, ERASED) for address in range(start, end))
    return binary, binary + bytes([ERASED]) * (-(end - start) % page)


def interrupt_contract(disassembly: str, reset: int, app_start: int, *, boot: bool) -> None:
    """Require the reset code to select its vector table; a bootloader must hand off safely."""
    startup = re.search(
        rf"^{reset:08x} <[^>]+>:\n(.*?)(?=^[0-9a-f]+ <__do_(?:clear_bss|copy_data)>:)",
        disassembly,
        re.MULTILINE | re.DOTALL,
    )
    if startup is None or not re.search(
        CCP_WRITE.format(value=IVSEL_BOOT if boot else 0), startup[1]
    ):
        msg = "missing protected IVSEL write in reset startup"
        raise FirmwareError(msg)
    if not boot and re.search(SOFTWARE_RESET, startup[1]):
        # The bootloader already cleared RSTFR, so a reset on empty flags loops back into it.
        msg = "application startup requests a software reset when RSTFR is clear"
        raise FirmwareError(msg)
    if boot:
        handoff = (
            rf"cli[^\n]*\n[^\n]*{CCP_WRITE.format(value=0)}"
            rf"(?:[^\n]*\n){{1,10}}[^\n]*jmp\s+0x{app_start:x}\b"
        )
        if re.search(handoff, disassembly) is None:
            msg = f"missing interrupt-disabled IVSEL handoff to 0x{app_start:X}"
            raise FirmwareError(msg)
