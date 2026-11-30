"""Live discovery reads the AVR serial of each adapter; links and ports never name a role."""

from pathlib import Path

import pytest

from tools.adapters.board_discovery import discover, parse_serial, retrying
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
