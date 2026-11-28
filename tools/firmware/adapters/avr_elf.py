"""AVR vector-table and ELF/HEX equivalence checks; pure functions over bytes and text."""

import re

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
