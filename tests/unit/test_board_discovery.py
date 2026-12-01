"""Live discovery reads the AVR serial of each adapter; links and ports never name a role."""

from pathlib import Path

import pytest

from tools.adapters.board_discovery import (
    NO_ECHO as NO_ECHO_REASON,
)
from tools.adapters.board_discovery import classify_probe, discover, parse_serial, retrying
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice

GATEWAY = bytes(range(1, 17))
RECEIVER = bytes(range(101, 117))
REGISTRY = {
    DeviceRole.GATEWAY: EnrolledDevice(GATEWAY, bytes(16)),
    DeviceRole.TRACKER: EnrolledDevice(RECEIVER, bytes(16)),
}


def _adapters(tmp_path: Path, *names: str) -> Path:
    """Create by-path style links; each name maps to the tty file of the same suffix."""
    links = tmp_path / "by-path"
    links.mkdir()
    for name in names:
        tty = tmp_path / f"tty-{name.split('@')[-1]}"
        tty.touch()
        (links / name.split("@")[0]).symlink_to(tty)
    return links


def test_serial_is_found_whatever_the_link_name(tmp_path: Path) -> None:
    """The role comes from the serial, not from the by-path name."""
    links = _adapters(tmp_path, "pci-x-usb-0:9:1.0-port0@a")
    found = discover(REGISTRY, by_path=links, probe=lambda _: GATEWAY, owned=lambda _: False)
    assert found.ports == {DeviceRole.GATEWAY: str((tmp_path / "tty-a").resolve())}


def test_two_links_to_one_tty_are_probed_once(tmp_path: Path) -> None:
    """The usb- and usbv2- aliases of one adapter are one board."""
    links = _adapters(tmp_path, "pci-usb-port0@a", "pci-usbv2-port0@a")
    probed: list[str] = []

    def probe(port: str) -> bytes:
        probed.append(port)
        return RECEIVER

    found = discover(REGISTRY, by_path=links, probe=probe, owned=lambda _: False)
    assert len(probed) == 1
    assert list(found.ports) == [DeviceRole.TRACKER]


def test_owned_port_is_unverified_and_not_probed(tmp_path: Path) -> None:
    """A port held by another process is never opened for identity."""
    links = _adapters(tmp_path, "pci-usb-port0@a")

    def probe(_: str) -> bytes:
        pytest.fail("owned port was probed")

    found = discover(REGISTRY, by_path=links, probe=probe, owned=lambda _: True)
    assert found.ports == {}
    assert found.unverified == (str((tmp_path / "tty-a").resolve()),)


def test_unknown_serial_is_reported_not_assigned(tmp_path: Path) -> None:
    """An unenrolled board is rejected."""
    links = _adapters(tmp_path, "pci-usb-port0@a")
    found = discover(REGISTRY, by_path=links, probe=lambda _: bytes(16), owned=lambda _: False)
    assert found.ports == {}
    assert len(found.unknown) == 1


def test_missing_directory_means_nothing_attached(tmp_path: Path) -> None:
    """No adapters is an empty assignment, not a crash."""
    found = discover(
        REGISTRY, by_path=tmp_path / "absent", probe=lambda _: None, owned=lambda _: False
    )
    assert found.ports == {}
    assert found.unverified == ()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (GATEWAY.hex() + "\n", GATEWAY),
        (GATEWAY.hex().upper(), GATEWAY),
        ("", None),
        ("short", None),
        ("zz" * 16, None),
        (GATEWAY.hex() + "00", None),
    ],
)
def test_probe_output_must_be_exactly_sixteen_hex_bytes(text: str, expected: bytes | None) -> None:
    """Anything but a 32-digit hex line is a failed read."""
    assert parse_serial(text) == expected


def test_unreadable_port_is_retried_before_it_is_called_unverified() -> None:
    """The UPDI link needs a re-sync after a previous session; a later attempt may read it."""
    answers = iter([None, None, GATEWAY])
    assert retrying(lambda _port: next(answers), attempts=3)("/dev/ttyUSB0") == GATEWAY


def test_retries_are_bounded() -> None:
    """A port that never answers is reported after the last attempt."""
    calls: list[str] = []

    def never(port: str) -> None:
        calls.append(port)

    assert retrying(never, attempts=3)("/dev/ttyUSB0") is None
    assert len(calls) == 3


NO_ECHO = (
    "UPDI echo mismatch: expected b'\\x00', received b''; "
    "expected_len=1, actual_len=0, read_timeout=1.0"
)
SILENT = (
    "UPDI response mismatch: expected None, received b''; requested_len=1, actual_len=0, "
    "read_timeout=1.0, read_duration_ns=1; last_tx=55 80"
)


@pytest.mark.parametrize(
    ("code", "text", "reason"),
    [
        (1, NO_ECHO, "no UPDI echo"),
        (1, SILENT, "target silent"),
        (1, "Cannot open serial port: [Errno 13] Permission denied", "cannot open port"),
        (124, "", "timed out"),
        (1, "garbage line", "unreadable: garbage line"),
    ],
)
def test_failed_probe_is_classified_by_its_cause(code: int, text: str, reason: str) -> None:
    """The user must learn why a port could not be identified, not only that it could not."""
    result = classify_probe(code, text)
    assert isinstance(result, str)
    assert reason in result


def test_successful_probe_yields_the_serial() -> None:
    """A clean exit with one hex line is the serial."""
    assert classify_probe(0, GATEWAY.hex() + "\n") == GATEWAY


def test_wiring_fault_is_reported_after_one_attempt() -> None:
    """A port with no UPDI echo cannot heal by retrying; report it at once."""
    calls: list[str] = []

    def dead(port: str) -> str:
        calls.append(port)
        return NO_ECHO_REASON

    assert retrying(dead, attempts=3)("/dev/ttyUSB0") == NO_ECHO_REASON
    assert len(calls) == 1


def test_transient_failure_keeps_its_last_reason() -> None:
    """After the last attempt the caller still learns why the read failed."""
    answers = iter(["target silent: a", "target silent: b", "target silent: c"])
    assert retrying(lambda _port: next(answers), attempts=3)("/dev/ttyUSB0") == "target silent: c"


def test_each_unusable_port_carries_its_reason(tmp_path: Path) -> None:
    """Held, unreadable and unenrolled ports each say what is wrong with them."""
    links = _adapters(tmp_path, "pci-a-port0@a", "pci-b-port0@b", "pci-c-port0@c")
    tty = {name: str((tmp_path / f"tty-{name}").resolve()) for name in "abc"}
    observed: dict[str, bytes | str] = {tty["b"]: NO_ECHO_REASON, tty["c"]: bytes(16)}
    found = discover(
        REGISTRY,
        by_path=links,
        probe=lambda port: observed[port],
        owned=lambda port: port == tty["a"],
    )
    assert "held by another process" in found.reasons[tty["a"]]
    assert found.reasons[tty["b"]] == NO_ECHO_REASON
    assert bytes(16).hex() in found.reasons[tty["c"]]
    assert found.unverified == (tty["a"], tty["b"])
    assert found.unknown == (tty["c"],)
