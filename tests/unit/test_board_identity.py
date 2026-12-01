"""Role assignment from AVR serials only: ports are never identity."""

import pytest

from tools.device_detection.board_identity import assign_roles, require
from tools.device_detection.evidence import DeviceRole

GATEWAY = bytes(range(1, 17))
RECEIVER = bytes(range(101, 117))
ENROLLED = {DeviceRole.GATEWAY: GATEWAY, DeviceRole.TRACKER: RECEIVER}


def test_gateway_is_found_on_any_port() -> None:
    """Any tty holding the enrolled serial is the Gateway."""
    found = assign_roles({"/dev/ttyUSB3": GATEWAY}, ENROLLED)
    assert found.ports == {DeviceRole.GATEWAY: "/dev/ttyUSB3"}
    assert require(found, DeviceRole.GATEWAY) == "/dev/ttyUSB3"


def test_both_boards_resolve_when_ports_are_swapped() -> None:
    """Swapping adapters never swaps roles."""
    first = assign_roles({"/dev/ttyUSB0": GATEWAY, "/dev/ttyUSB1": RECEIVER}, ENROLLED)
    second = assign_roles({"/dev/ttyUSB0": RECEIVER, "/dev/ttyUSB1": GATEWAY}, ENROLLED)
    assert first.ports == {DeviceRole.GATEWAY: "/dev/ttyUSB0", DeviceRole.TRACKER: "/dev/ttyUSB1"}
    assert second.ports == {DeviceRole.GATEWAY: "/dev/ttyUSB1", DeviceRole.TRACKER: "/dev/ttyUSB0"}


def test_absent_gateway_is_rejected_when_only_receiver_is_attached() -> None:
    """A missing role is an error even when the other board is present."""
    found = assign_roles({"/dev/ttyUSB0": RECEIVER}, ENROLLED)
    assert require(found, DeviceRole.TRACKER) == "/dev/ttyUSB0"
    with pytest.raises(OSError, match=r"gateway.*not attached"):
        require(found, DeviceRole.GATEWAY)


def test_unknown_serial_is_never_assigned() -> None:
    """An unenrolled board gets no role."""
    found = assign_roles({"/dev/ttyUSB0": bytes(16)}, ENROLLED)
    assert found.ports == {}
    assert found.unknown == ("/dev/ttyUSB0",)


def test_one_serial_on_two_ports_is_ambiguous() -> None:
    """The same serial on two ttys is rejected."""
    with pytest.raises(ValueError, match="ambiguous"):
        assign_roles({"/dev/ttyUSB0": GATEWAY, "/dev/ttyUSB1": GATEWAY}, ENROLLED)


def test_missing_role_names_unverified_ports() -> None:
    """Unreadable ports are named because the role may be behind one."""
    found = assign_roles({"/dev/ttyUSB2": None}, ENROLLED)
    assert found.unverified == ("/dev/ttyUSB2",)
    with pytest.raises(OSError, match=r"/dev/ttyUSB2"):
        require(found, DeviceRole.GATEWAY)


def test_missing_role_error_explains_every_unusable_port() -> None:
    """The OSError names each port with its cause so the next physical action is clear."""
    observed: dict[str, bytes | str | None] = {
        "/dev/ttyUSB0": "no UPDI echo: re-seat",
        "/dev/ttyUSB1": bytes(16),
    }
    found = assign_roles(observed, ENROLLED)
    with pytest.raises(OSError, match=r"/dev/ttyUSB0.*no UPDI echo.*\n?.*/dev/ttyUSB1"):
        require(found, DeviceRole.GATEWAY)
