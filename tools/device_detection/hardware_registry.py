"""Load the reviewed bench enrollment without probing or assigning live adapters."""

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from tools.device_detection.evidence import DeviceRole

ROOT = Path(__file__).resolve().parents[2]
_ROLES = {"gateway": DeviceRole.GATEWAY, "receiver": DeviceRole.TRACKER}


@dataclass(frozen=True)
class EnrolledDevice:
    """Reviewed MCU serial and full fuse snapshot; the USB port is never identity."""

    serial_number: bytes
    fuses: bytes


def load_hardware_registry(path: Path | None = None) -> dict[DeviceRole, EnrolledDevice]:
    """Validate an enrollment and reject duplicate serials."""
    path = path if path is not None else ROOT / "hardware/enrollment.toml"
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
            or board.keys() != {"device_serial_hex", "fuses_hex", "design"}
            or not all(isinstance(value, str) and value for value in board.values())
        ):
            msg = f"{name}: malformed hardware enrollment"
            raise ValueError(msg)
        serial, fuses = board["device_serial_hex"], board["fuses_hex"]
        if not re.fullmatch(r"[0-9a-fA-F]{32}", serial) or not re.fullmatch(
            r"[0-9a-fA-F]{32}", fuses
        ):
            msg = f"{name}: invalid MCU serial or fuse bytes"
            raise ValueError(msg)
        result[role] = EnrolledDevice(bytes.fromhex(serial), bytes.fromhex(fuses))

    if len({entry.serial_number for entry in result.values()}) != len(result):
        msg = "hardware registry repeats an MCU serial"
        raise ValueError(msg)
    return result
