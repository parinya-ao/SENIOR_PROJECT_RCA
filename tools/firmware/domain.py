"""Immutable firmware values; every property derives from the validated bytes."""

import binascii
import hashlib
from dataclasses import dataclass
from enum import StrEnum

from tools.contract.schema import Contract
from tools.core.geometry import FlashGeometry, FlashRegion
from tools.core.identity import DeviceRole


class FirmwareFormat(StrEnum):
    """Container formats an external image may arrive in."""

    HEX = "hex"
    BIN = "bin"


@dataclass(frozen=True)
class FirmwareMetadata:
    """What the supplier states about an image; the bytes are checked against it."""

    version: int
    format: FirmwareFormat
    mcu: str
    base_address: int | None = None
    build_id: str | None = None


@dataclass(frozen=True)
class FirmwareTarget:
    """Where an image must be linked and how much of it a consumer can carry."""

    role: DeviceRole
    region: FlashRegion
    boot_region: FlashRegion | None
    geometry: FlashGeometry
    capacity: int

    @classmethod
    def for_role(cls, contract: Contract, role: DeviceRole) -> FirmwareTarget:
        """Return the target for the Receiver application or the Gateway-embedded copy.

        Both carry the Receiver application, so both are linked at the Receiver
        origin; the Gateway differs only in how many bytes its image window holds.
        """
        receiver = contract.receiver
        capacity = receiver.app_region.size
        if role is DeviceRole.GATEWAY:
            window = contract.gateway.image_source
            if window is None:
                msg = "gateway contract has no embedded image window"
                raise ValueError(msg)
            capacity = window.size
        return cls(role, receiver.app_region, receiver.boot_region, contract.geometry, capacity)


@dataclass(frozen=True)
class FirmwareImage:
    """Validated firmware bytes plus the facts derived from them."""

    start: int
    payload: bytes
    geometry: FlashGeometry

    @property
    def size(self) -> int:
        """Payload length in bytes."""
        return len(self.payload)

    @property
    def end(self) -> int:
        """Exclusive end address of the payload."""
        return self.start + self.size

    @property
    def sha256(self) -> str:
        """Hex SHA-256 of the payload only."""
        return hashlib.sha256(self.payload).hexdigest()

    @property
    def crc32(self) -> int:
        """CRC-32 of the payload only."""
        return binascii.crc32(self.payload)

    @property
    def page_count(self) -> int:
        """Flash pages needed to hold the payload."""
        return self.geometry.pages(self.size)

    @property
    def programming_bytes(self) -> bytes:
        """Payload padded with the erased value to a whole page, for page writes."""
        pad = self.geometry.padded(self.size) - self.size
        return self.payload + bytes([self.geometry.erased_byte]) * pad

    def region_bytes(self, region: FlashRegion) -> bytes:
        """Payload extended with the erased value over ``region``, for readback compare."""
        pad = region.size - self.size
        return self.payload + bytes([self.geometry.erased_byte]) * pad


@dataclass(frozen=True)
class ValidatedFirmware:
    """An image that passed every ingestion check, with the metadata it was checked against."""

    image: FirmwareImage
    metadata: FirmwareMetadata
