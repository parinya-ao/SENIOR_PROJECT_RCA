"""Load the reviewed bench enrollment without probing or assigning live adapters."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from tools.device_detection.evidence import DeviceRole

ROOT = Path(__file__).resolve().parents[2]
_ROLES = {"gateway": DeviceRole.GATEWAY, "receiver": DeviceRole.TRACKER}
_USB_BY_PATH = Path("/dev/serial/by-path")


@dataclass(frozen=True)
class EnrolledDevice:
    """Reviewed USB locator, MCU serial and full fuse snapshot."""

    port_path: str
    serial_number: bytes
    fuses: bytes


def load_hardware_registry(path: Path | None = None) -> dict[DeviceRole, EnrolledDevice]:
    """Validate an enrollment and reject duplicate serials or port locators."""
    path = path if path is not None else ROOT / "config/current_hardware.toml"
    with path.open("rb") as source:
        document = tomllib.load(source)
    if document.keys() != _ROLES.keys():
        msg = "hardware registry requires exactly the gateway and receiver"
        raise ValueError(msg)

    result: dict[DeviceRole, EnrolledDevice] = {}
    for name, role in _ROLES.items():
        board = document[name]
        if (
            not isinstance(board, dict)
            or board.keys() != {"port_path", "device_serial_hex", "fuses_hex", "design"}
            or not all(isinstance(value, str) and value for value in board.values())
        ):
            msg = f"{name}: malformed hardware enrollment"
            raise ValueError(msg)
        port, serial, fuses = board["port_path"], board["device_serial_hex"], board["fuses_hex"]
        if (
            Path(port).parent != _USB_BY_PATH
            or not re.fullmatch(r"[A-Za-z0-9_:.-]+-port[0-9]+", Path(port).name)
            or not re.fullmatch(r"[0-9a-fA-F]{32}", serial)
            or not re.fullmatch(r"[0-9a-fA-F]{32}", fuses)
        ):
            msg = f"{name}: invalid stable adapter path, MCU serial, or fuse bytes"
            raise ValueError(msg)
        result[role] = EnrolledDevice(port, bytes.fromhex(serial), bytes.fromhex(fuses))

    if len({entry.port_path for entry in result.values()}) != len(result) or len(
        {entry.serial_number for entry in result.values()}
    ) != len(result):
        msg = "hardware registry repeats an adapter path or MCU serial"
        raise ValueError(msg)
    return result


def hardware_ports(path: Path | None = None) -> dict[str, str]:
    """Expose the legacy build-role labels used by the existing bench tools."""
    registry = load_hardware_registry(path)
    return {name: registry[role].port_path for name, role in _ROLES.items()}
