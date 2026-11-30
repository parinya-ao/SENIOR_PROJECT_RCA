"""Mailbox HIL adapter: production BlockLink behind a small host-testable port."""

from typing import Any

import pytest
from tests.unit.test_block_link import BASE, Target, _serial_updi, block_link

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


def test_reset_restarts_a_cpu_stopped_by_ocd() -> None:
    """OCD stop-on-reset halts the core; the port must let it run before probing again."""
    serial = _serial_updi(Target())
    port = attach(serial)
    calls: list[str] = []
    _recording(serial, calls)
    serial.updi.reset = lambda: calls.append("updi-reset")
    port.reset()
    assert calls == ["reset", "updi-reset", "recv1"]


def test_attach_restarts_a_cpu_left_stopped_by_an_earlier_reset() -> None:
    """A new session first releases a halted core, then probes the mailbox."""
    serial = _serial_updi(Target())
    calls: list[str] = []
    _recording(serial, calls)
    attach(serial)
    assert calls.index("recv1") < calls.index("attach_block")
