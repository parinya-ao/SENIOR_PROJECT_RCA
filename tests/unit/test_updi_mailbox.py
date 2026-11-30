"""Mailbox HIL adapter: production BlockLink behind a small host-testable port."""

import gc
from types import SimpleNamespace
from typing import Any

import pytest
from tests.unit.test_block_link import BASE, Target, _serial_updi, block_link, upditerm

from tools.adapters.updi_mailbox import TransportFailure, UpdiMailbox, attach


def _port(target: Target) -> UpdiMailbox:
    serial = _serial_updi(target)
    return attach(serial)


def test_put_then_get_roundtrip_uses_block_link() -> None:
    """Bytes put reach the firmware rx buffer; a firmware line comes back through get."""
    target = Target()
    port = _port(target)
    port.put(b"@H 0000000A\n")
    target.say(b"hello\n")
    assert target.received == [b"@H 0000000A\n"]
    assert port.get() == b"hello\n"


def test_block_error_becomes_transport_failure_kind_block() -> None:
    """A target that left block mode is a typed failure, never a raw BlockError."""
    target = Target()
    port = _port(target)
    target.mem[BASE + block_link.OFF_MODE] = 0
    with pytest.raises(TransportFailure) as caught:
        port.get()
    assert caught.value.kind == "block"


def test_peek_and_poke_address_mailbox_offsets() -> None:
    """Fault injection edits only mailbox bytes relative to the published base."""
    target = Target()
    port = _port(target)
    port.poke(block_link.OFF_RX_LEN, 3)
    assert target.mem[BASE + block_link.OFF_RX_LEN] == 3
    assert port.peek(block_link.OFF_MAGIC, 1) == bytes([block_link.MAGIC])


def test_reattach_reprobes_and_enables() -> None:
    """After a reset the mailbox is found again and block mode is switched back on."""
    target = Target()
    port = _port(target)
    target.mem[BASE + block_link.OFF_MODE] = 0
    port.reattach()
    assert target.mem[BASE + block_link.OFF_MODE] == 1


def test_reattach_without_mailbox_raises_oserror() -> None:
    """Firmware that no longer publishes a mailbox is not silently accepted."""
    target = Target()
    port = _port(target)
    target.mem[0x1C], target.mem[0x1D] = 0, 0
    with pytest.raises(OSError, match="mailbox"):
        port.reattach()


def _recording(serial: Any, calls: list[str]) -> None:
    """Record reset/recv1/attach_block calls on a session while keeping their behavior."""
    originals = {name: getattr(serial, name) for name in ("reset", "recv1", "attach_block")}
    for name, original in originals.items():

        def wrapper(*args: Any, _n: str = name, _o: Any = original, **kwargs: Any) -> Any:
            calls.append(_n)
            return _o(*args, **kwargs)

        setattr(serial, name, wrapper)


def test_reset_and_resume_runs_the_halted_core_and_waits_for_the_mailbox() -> None:
    """After a reset the core is halted; the canonical reset resumes it and proves the mailbox."""
    target = Target()
    port = _port(target)
    recovery = port.reset()
    assert recovery.halted is True
    assert target.resets == 1
    assert not target.halted
    assert port.peek(block_link.OFF_MAGIC, 1) == bytes([block_link.MAGIC])
    assert 0 <= recovery.resume_ms <= recovery.operational_ms


def test_reset_gives_up_after_the_timeout_without_a_second_reset() -> None:
    """Firmware that never boots is a failure, not something extra resets can hide."""
    target = Target()
    port = _port(target)
    target.restart_ok = False
    with pytest.raises(TransportFailure) as caught:
        port.reset(timeout=0.2)
    assert caught.value.kind == "recovery"
    assert target.resets == 1


def test_reset_reports_a_core_that_halts_again_after_resume() -> None:
    """An unexpected second halt is an error, never silently resumed again."""
    target = Target()
    port = _port(target)
    target.rehalt = True
    with pytest.raises(TransportFailure) as caught:
        port.reset()
    assert caught.value.kind == "recovery"
    assert "halted again" in str(caught.value)


def test_ordinary_access_never_resumes_an_intentionally_halted_core() -> None:
    """Only a session start and the canonical reset run the core; reads leave a debugger halt."""
    target = Target()
    port = _port(target)
    target.halted = True
    port.peek(block_link.OFF_MAGIC, 1)
    assert target.halted


def test_attach_restarts_a_cpu_left_stopped_by_an_earlier_reset() -> None:
    """A new session first releases a halted core, then probes the mailbox."""
    serial = _serial_updi(Target())
    calls: list[str] = []
    _recording(serial, calls)
    attach(serial)
    assert calls.index("recv1") < calls.index("attach_block")


def test_memory_access_reaches_absolute_sram_addresses() -> None:
    """A firmware buffer published in a reply is read and filled by absolute address."""
    target = Target()
    port = _port(target)
    port.write_memory(0x6000, bytes(range(200)))
    assert bytes(target.mem[0x6000 + i] for i in range(200)) == bytes(range(200))
    assert port.read_memory(0x6000, 200) == bytes(range(200))


def test_close_ends_the_updi_session_before_returning() -> None:
    """A closed session never writes to the port again: its destructor must not run later.

    A deferred destructor fires while the next session is mid-frame on the same port and
    corrupts it (an echo mismatch on the first byte of that session's next instruction).
    """
    target = Target()
    serial = _serial_updi(target)
    ser = serial.updi.ser
    ser.closed = False
    ser.dev = SimpleNamespace(baudrate=115200, close=lambda: setattr(ser, "closed", True))
    sent: list[bytes] = []
    send = ser.send

    def record(data: bytes) -> None:
        sent.append(bytes(data))
        send(data)

    ser.send = record
    port = attach(serial)
    port.close()
    disable = bytes([upditerm.SYNCH, upditerm.STCS | upditerm.CTRLB, upditerm.UPDIDIS])
    assert sent.count(disable) == 1
    assert ser.closed
    writes = len(sent)
    del port, serial
    gc.collect()
    assert len(sent) == writes
