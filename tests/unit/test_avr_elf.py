"""AVR ELF checks: vector table, reset entry and ELF/HEX equivalence."""

import pytest

from tools.core.errors import FirmwareError
from tools.firmware.adapters import avr_elf

ORIGIN = 0x6000
TEXT_END = ORIGIN + 0x400
DISASSEMBLY = f"{ORIGIN:08x} <__vectors>:\n"


def _jmp(target: int) -> bytes:
    """Encode an AVR JMP to a byte address (independent of the decoder)."""
    word = target // 2
    first = 0x940C | ((word >> 17) & 0x1F) << 4 | ((word >> 16) & 1)
    return first.to_bytes(2, "little") + (word & 0xFFFF).to_bytes(2, "little")


def _table(targets: list[int]) -> dict[int, int]:
    memory: dict[int, int] = {}
    for index, target in enumerate(targets):
        for offset, byte in enumerate(_jmp(target)):
            memory[ORIGIN + index * 4 + offset] = byte
    return memory


def test_valid_vectors_return_reset_target() -> None:
    """Every vector jumps inside .text after the table; reset is returned."""
    inside = ORIGIN + 0x200
    memory = _table([inside] * avr_elf.AVR_VECTORS)
    assert avr_elf.check_vectors(DISASSEMBLY, memory, ORIGIN, TEXT_END) == inside


def test_bad_vector_outside_text() -> None:
    """A vector pointing past .text is rejected with its index."""
    inside = ORIGIN + 0x200
    targets = [inside] * avr_elf.AVR_VECTORS
    targets[5] = TEXT_END + 0x100
    with pytest.raises(FirmwareError, match="vector 5"):
        avr_elf.check_vectors(DISASSEMBLY, _table(targets), ORIGIN, TEXT_END)


def test_bad_reset_entry_not_a_jump() -> None:
    """A reset slot that is not RJMP/JMP is not an entry."""
    memory = _table([ORIGIN + 0x200] * avr_elf.AVR_VECTORS)
    for offset in range(4):
        memory[ORIGIN + offset] = 0xFF
    with pytest.raises(FirmwareError, match="RJMP/JMP"):
        avr_elf.check_vectors(DISASSEMBLY, memory, ORIGIN, TEXT_END)


def test_vector_origin_must_match_contract() -> None:
    """The ELF's __vectors address must equal the contract origin."""
    memory = _table([ORIGIN + 0x200] * avr_elf.AVR_VECTORS)
    with pytest.raises(FirmwareError, match="origin"):
        avr_elf.check_vectors("00005800 <__vectors>:\n", memory, ORIGIN, TEXT_END)


def test_elf_hex_mismatch_reported_at_first_difference() -> None:
    """ELF and HEX bytes must be identical over the shared span."""
    elf = {ORIGIN + i: i & 0xFF for i in range(8)}
    hex_memory = dict(elf) | {ORIGIN + 3: 0xEE}
    with pytest.raises(FirmwareError, match="0x6003"):
        avr_elf.require_equal(elf, hex_memory)
    avr_elf.require_equal(elf, dict(elf))


def test_rjmp_reset_decodes_negative_offset() -> None:
    """RJMP with a negative offset is decoded relative to the instruction."""
    assert avr_elf.reset_target(bytes.fromhex("52c00000"), 0x5800) == 0x58A6
    assert avr_elf.reset_target(bytes.fromhex("0c94002c"), 0) == 0x5800


def test_image_has_erased_gaps_and_separate_rounded_write_range() -> None:
    """Use the linked address as offset zero and leave flash holes erased."""
    loads = [avr_elf.LoadRange(".text", 0x6000, 4, 0), avr_elf.LoadRange(".data", 0x6200, 1, 4)]
    memory = avr_elf.validate_loads(loads, b"abcdX", 0x6000, 0x20000, 512)
    binary, padded = avr_elf.image_bytes(memory, 0x6000, 512)
    assert binary == b"abcd" + b"\xff" * 508 + b"X"
    assert padded == binary + b"\xff" * 511


@pytest.mark.parametrize("name", [".data", ".bootloader"])
def test_load_crossing_region_end_is_rejected(name: str) -> None:
    """Check each load address rather than total used Flash."""
    loads = [avr_elf.LoadRange(".text", 0, 4, 0), avr_elf.LoadRange(name, 0x5FFF, 2, 4)]
    with pytest.raises(FirmwareError, match=name):
        avr_elf.validate_loads(loads, b"abcdef", 0, 0x6000, 512)


def test_overlapping_load_sections_are_rejected() -> None:
    """An ELF must describe a single unambiguous byte at each load address."""
    loads = [avr_elf.LoadRange(".text", 0x6000, 4, 0), avr_elf.LoadRange(".data", 0x6003, 2, 4)]
    with pytest.raises(FirmwareError, match="overlap"):
        avr_elf.validate_loads(loads, b"abcdef", 0x6000, 0x20000, 512)
