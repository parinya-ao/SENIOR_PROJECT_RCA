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


APP_START = 0x6000
RESET_TARGET = 0x61BE
# DxCore's default init_reset_flags(): read RSTFR, clear it, and write RSTCTRL.SWRR when it was 0.
SOFTWARE_RESET_WHEN_EMPTY = """\
    61d2:\t81 11       \tcpse\tr24, r1
    61d4:\t05 c0       \trjmp\t.+10     \t; 0x61e0
    61d6:\t98 ed       \tldi\tr25, 0xD8\t; 216
    61d8:\t21 e0       \tldi\tr18, 0x01\t; 1
    61da:\t94 bf       \tout\t0x34, r25\t; 52
    61dc:\t20 93 41 00 \tsts\t0x0041, r18\t; 0x800041
"""


def _startup(ivsel: int, init3_extra: str = "") -> str:
    """Disassembly of a reset path: save RSTFR, optional extra code, then the IVSEL write."""
    return (
        f"{RESET_TARGET:08x} <__ctors_end>:\n"
        "    61be:\t11 24       \teor\tr1, r1\n"
        "000061ca <_Z15_initThreeStuffv>:\n"
        "    61ca:\t80 91 40 00 \tlds\tr24, 0x0040\n"
        "    61ce:\t80 93 40 00 \tsts\t0x0040, r24\n"
        f"{init3_extra}"
        "    61e0:\t8c bb       \tout\t0x1c, r24\t; 28\n"
        "    61e2:\t88 ed       \tldi\tr24, 0xD8\t; 216\n"
        f"    61e4:\t90 e0       \tldi\tr25, 0x{ivsel:02X}\t; {ivsel}\n"
        "    61e6:\t84 bf       \tout\t0x34, r24\t; 52\n"
        "    61e8:\t90 93 10 01 \tsts\t0x0110, r25\t; 0x800110\n"
        "000061ec <__do_clear_bss>:\n"
    )


def test_receiver_startup_keeps_the_reset_cause_without_resetting() -> None:
    """The app's reset path may save RSTFR, but never reset when the bootloader cleared it."""
    avr_elf.interrupt_contract(_startup(0), RESET_TARGET, APP_START, boot=False)


def test_receiver_startup_that_resets_on_empty_flags_is_rejected() -> None:
    """A jump from the bootloader leaves RSTFR clear, so a reset on empty flags loops forever."""
    disassembly = _startup(0, SOFTWARE_RESET_WHEN_EMPTY)
    with pytest.raises(FirmwareError, match="software reset"):
        avr_elf.interrupt_contract(disassembly, RESET_TARGET, APP_START, boot=False)


def test_bootloader_startup_keeps_the_default_reset_check() -> None:
    """Only the application changes: a bootloader is entered by a real reset and may keep it."""
    handoff = (
        "    4000:\tf8 94       \tcli\n"
        "    4002:\t88 ed       \tldi\tr24, 0xD8\t; 216\n"
        "    4004:\t90 e0       \tldi\tr25, 0x00\t; 0\n"
        "    4006:\t84 bf       \tout\t0x34, r24\t; 52\n"
        "    4008:\t90 93 10 01 \tsts\t0x0110, r25\t; 0x800110\n"
        "    400c:\t0c 94 00 30 \tjmp\t0x6000\t; 0x6000 <__vectors>\n"
    )
    disassembly = _startup(0x40, SOFTWARE_RESET_WHEN_EMPTY) + handoff
    avr_elf.interrupt_contract(disassembly, RESET_TARGET, APP_START, boot=True)
