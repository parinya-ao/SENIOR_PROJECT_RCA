"""Firmware FOTA lines become typed events; unknown or malformed lines are never dropped."""

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import (
    CapturedLine,
    FotaName,
    StreamKind,
    parse_fota,
)

BUILD = "ab" * 32


def captured(
    text: str,
    role: DeviceRole = DeviceRole.GATEWAY,
    stream: StreamKind = StreamKind.STDOUT,
) -> CapturedLine:
    """Build a captured line as the capture adapter would deliver it."""
    return CapturedLine(role, 1, 1, 10, stream, text)


def test_session_events_carry_the_session_and_origin() -> None:
    """START, SUCCESS and FAILED are bound to an eight-digit session."""
    event = parse_fota(captured("[GATEWAY] FOTA_START 0000002A"))
    assert event is not None
    assert (event.name, event.session, event.origin) == (FotaName.START, 42, DeviceRole.GATEWAY)


def test_ready_and_boot_carry_the_build_id() -> None:
    """The receiver names the image it runs."""
    event = parse_fota(captured(f"[RECEIVER] FOTA_READY {BUILD}", DeviceRole.TRACKER))
    assert event is not None
    assert (event.name, event.build_id, event.origin) == (
        FotaName.READY,
        BUILD,
        DeviceRole.TRACKER,
    )


def test_metrics_line_values_are_hexadecimal_integers() -> None:
    """The receiver's poll statistics decode as three integers."""
    event = parse_fota(
        captured("[RECEIVER] FOTA_METRICS 00000010 00000020 0003", DeviceRole.TRACKER)
    )
    assert event is not None
    assert event.values == (0x10, 0x20, 3)


def test_action_lines_name_the_firmware_action_and_ticket() -> None:
    """The ordinal maps to the C++ ActionKind enumerator."""
    event = parse_fota(captured("[S] 03 00A1"))
    assert event is not None
    assert (event.name, event.action, event.ticket, event.origin) == (
        FotaName.ACTION,
        "kSendRound",
        0xA1,
        DeviceRole.GATEWAY,
    )
    receiver = parse_fota(captured("[R] 17 0001", DeviceRole.TRACKER))
    assert receiver is not None
    assert (receiver.action, receiver.origin) == ("kPageAck", DeviceRole.TRACKER)


def test_unknown_action_ordinal_is_kept_not_dropped() -> None:
    """An ordinal the host does not know is a parser error the metrics can count."""
    event = parse_fota(captured("[S] FF 0001"))
    assert event is not None
    assert (event.name, event.values) == (FotaName.UNKNOWN_ACTION, (255,))


def test_malformed_fota_line_is_kept_not_dropped() -> None:
    """A FOTA line that does not parse is reported as malformed."""
    event = parse_fota(captured("[GATEWAY] FOTA_START zz"))
    assert event is not None
    assert event.name is FotaName.MALFORMED


def test_unrelated_and_non_stdout_lines_are_ignored() -> None:
    """Host commands, stderr and chatter are not firmware events."""
    assert parse_fota(captured("boot ok")) is None
    assert parse_fota(captured("[GATEWAY] FOTA_START 00000001", stream=StreamKind.STDERR)) is None
    assert parse_fota(captured("?", stream=StreamKind.HOST)) is None


def test_origin_can_disagree_with_the_capturing_role() -> None:
    """A receiver line arriving on the gateway port exposes swapped boards."""
    event = parse_fota(captured(f"[RECEIVER] FOTA_BOOT {BUILD}", DeviceRole.GATEWAY))
    assert event is not None
    assert event.origin is DeviceRole.TRACKER
    assert event.line.role is DeviceRole.GATEWAY
