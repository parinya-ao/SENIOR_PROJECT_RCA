"""Assign enrolled roles to live ports using only the AVR unique serial."""

from collections.abc import Mapping
from dataclasses import dataclass

from tools.device_detection.evidence import DeviceRole


@dataclass(frozen=True)
class BoardAssignment:
    """Ports proven to hold an enrolled board, plus ports that were not."""

    ports: dict[DeviceRole, str]
    unknown: tuple[str, ...]
    unverified: tuple[str, ...]


def assign_roles(
    observed: Mapping[str, bytes | None], enrolled: Mapping[DeviceRole, bytes]
) -> BoardAssignment:
    """Map ports to roles; None means the serial could not be read on that port."""
    by_serial = {serial: role for role, serial in enrolled.items()}
    ports: dict[DeviceRole, str] = {}
    unknown: list[str] = []
    unverified: list[str] = []
    for port, serial in sorted(observed.items()):
        if serial is None:
            unverified.append(port)
        elif (role := by_serial.get(serial)) is None:
            unknown.append(port)
        elif role in ports:
            msg = f"ambiguous: {role.value.lower()} serial found on {ports[role]} and {port}"
            raise ValueError(msg)
        else:
            ports[role] = port
    return BoardAssignment(ports, tuple(unknown), tuple(unverified))


def require(assignment: BoardAssignment, role: DeviceRole) -> str:
    """Return the port of an enrolled board or explain why it is not usable."""
    if role in assignment.ports:
        return assignment.ports[role]
    msg = f"enrolled {role.value.lower()} board is not attached"
    if assignment.unverified:
        msg += f"; could not read the serial on {', '.join(assignment.unverified)}"
    raise OSError(msg)
