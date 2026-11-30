"""`upditerm -s` prints SIGROW.SERNUM from the data space and never resets or programs."""

import argparse
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SERNUM = bytes(range(0x20, 0x30))
SIGROW_SERNUM = 0x1110


def _load() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "third_party/upditerm/upditerm.py"
    spec = importlib.util.spec_from_file_location("upditerm_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))  # upditerm imports its sibling block_link
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def test_serial_flag_prints_the_sixteen_sernum_bytes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reads 0x1110..0x111F as 16-bit-addressed bytes and prints them as hex."""
    module = _load()
    reads: list[int] = []

    class FakeUpdi:
        """Serves SERNUM and refuses anything that would reset or write."""

        def __init__(self, _port: str, _baud: int) -> None:
            """Open nothing."""

        def lds(self, address: int) -> int:
            """Return one SERNUM byte."""
            reads.append(address)
            return SERNUM[address - SIGROW_SERNUM]

        def reset(self) -> None:
            pytest.fail("serial read must not reset")

    monkeypatch.setattr(module, "UPDI", FakeUpdi)
    module.main(argparse.Namespace(v=False, i=False, s=True, port="p", baudrate=38400))
    assert capsys.readouterr().out.strip() == SERNUM.hex()
    assert reads == list(range(SIGROW_SERNUM, SIGROW_SERNUM + 16))


def test_byte_loads_always_carry_a_full_16_bit_address() -> None:
    """Byte loads use a full 16-bit address, never the 8-bit form.

    The 8-bit form reuses the previous high byte, so a flag read after a mailbox read hit the
    wrong SRAM on real hardware (GPIOR2 read 0x77 after a 0x448f load).
    """
    module = _load()
    sent: list[list[int]] = []

    link = object.__new__(module.UPDI)
    link.ser = None
    link.instr = sent.append
    link.recv = lambda _count: b"\x01"
    assert link.lds8(0x1E) == 1
    assert sent == [[0x04, 0x1E, 0x00]]
