"""Enrollment identifies boards by AVR serial and fuses, never by USB locator."""

from pathlib import Path

import pytest

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import load_hardware_registry

GATEWAY = "42032240221023150129012600000000"
RECEIVER = "42032240221092150158013400000000"
FUSES = "0000f0ffffd2f80000ffffffffffffff"


def _board(serial: str, extra: str = "") -> str:
    return f'device_serial_hex = "{serial}"\nfuses_hex = "{FUSES}"\ndesign = "x"\n{extra}'


def _write(tmp_path: Path, gateway: str, receiver: str) -> Path:
    path = tmp_path / "enrollment.toml"
    path.write_text(f"[gateway]\n{gateway}\n[receiver]\n{receiver}\n")
    return path


def test_enrollment_without_locators_loads(tmp_path: Path) -> None:
    """Serial and fuses are the whole identity."""
    registry = load_hardware_registry(_write(tmp_path, _board(GATEWAY), _board(RECEIVER)))
    assert registry[DeviceRole.GATEWAY].serial_number == bytes.fromhex(GATEWAY)
    assert registry[DeviceRole.TRACKER].fuses == bytes.fromhex(FUSES)


def test_enrollment_with_a_locator_is_rejected(tmp_path: Path) -> None:
    """A stale USB locator must not survive as hidden identity."""
    path = _write(
        tmp_path, _board(GATEWAY, 'port_path = "/dev/serial/by-path/x-port0"'), _board(RECEIVER)
    )
    with pytest.raises(ValueError, match="malformed"):
        load_hardware_registry(path)


def test_repeated_serial_is_rejected(tmp_path: Path) -> None:
    """Two roles cannot share one MCU serial."""
    with pytest.raises(ValueError, match="repeats"):
        load_hardware_registry(_write(tmp_path, _board(GATEWAY), _board(GATEWAY)))


def test_repository_enrollment_loads() -> None:
    """The reviewed bench file satisfies the locator-free schema."""
    assert set(load_hardware_registry()) == {DeviceRole.GATEWAY, DeviceRole.TRACKER}
