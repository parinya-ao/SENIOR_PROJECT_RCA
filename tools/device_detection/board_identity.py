"""Assign enrolled roles to live ports using only the AVR unique serial."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from tools.device_detection.evidence import DeviceRole


@dataclass(frozen=True)
class BoardAssignment:
    """Ports proven to hold an enrolled board, plus ports that were not."""

    ports: dict[DeviceRole, str]
    unknown: tuple[str, ...]
    unverified: tuple[str, ...]
    reasons: dict[str, str] = field(default_factory=dict)


def assign_roles(
    observed: Mapping[str, bytes | str | None], enrolled: Mapping[DeviceRole, bytes]
) -> BoardAssignment:
    """Map ports to roles; a str (or None) means the serial could not be read, and why."""
    by_serial = {serial: role for role, serial in enrolled.items()}
    ports: dict[DeviceRole, str] = {}
    unknown: list[str] = []
    unverified: list[str] = []
    reasons: dict[str, str] = {}
    for port, serial in sorted(observed.items()):
        if serial is None or isinstance(serial, str):
            unverified.append(port)
            reasons[port] = serial or "serial unreadable"
        elif (role := by_serial.get(serial)) is None:
            unknown.append(port)
            reasons[port] = f"serial {serial.hex()} is not enrolled"
        elif role in ports:
            msg = f"ambiguous: {role.value.lower()} serial found on {ports[role]} and {port}"
            raise ValueError(msg)
        else:
            ports[role] = port
    return BoardAssignment(ports, tuple(unknown), tuple(unverified), reasons)


def require(assignment: BoardAssignment, role: DeviceRole) -> str:
    """Return the port of an enrolled board or explain why it is not usable."""
    if role in assignment.ports:
        return assignment.ports[role]
    msg = f"enrolled {role.value.lower()} board is not attached"
    msg += "".join(f"\n  {port}: {why}" for port, why in sorted(assignment.reasons.items()))
    raise OSError(msg)
