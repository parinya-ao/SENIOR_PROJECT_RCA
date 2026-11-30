"""Device roles and the identity facts used to select a physical target."""

from dataclasses import dataclass
from enum import StrEnum


class DeviceRole(StrEnum):
    """The two FOTA device roles."""

    RECEIVER = "receiver"
    GATEWAY = "gateway"


@dataclass(frozen=True)
class DeviceIdentity:
    """Enrolled identity of one physical device; never inferred from a port name."""

    role: DeviceRole
    usb_path: str
    signature: str
    serial: str
