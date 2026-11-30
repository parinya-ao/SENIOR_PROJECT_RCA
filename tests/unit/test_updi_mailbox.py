"""Mailbox HIL adapter: production BlockLink behind a small host-testable port."""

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
