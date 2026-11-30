"""Strict table validation and the frozen values a loaded contract exposes."""

from collections.abc import Mapping
from dataclasses import dataclass

from tools.core.errors import ContractError
from tools.core.geometry import FlashGeometry, FlashRegion


def require_keys(
    table: Mapping[str, object],
    name: str,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> None:
    """Reject a table with missing or unknown keys; there are no silent defaults."""
    missing = required - table.keys()
    unknown = table.keys() - required - optional
    if missing or unknown:
        msg = f"[{name}] missing {sorted(missing)} unknown {sorted(unknown)}"
        raise ContractError(msg)


def integer(table: Mapping[str, object], name: str, key: str) -> int:
    """Return an integer field; booleans are not integers here."""
    value = table[key]
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"[{name}].{key} must be an integer"
        raise ContractError(msg)
    return value


def boolean(table: Mapping[str, object], name: str, key: str) -> bool:
    """Return a TOML boolean without coercion."""
    value = table[key]
    if not isinstance(value, bool):
        msg = f"[{name}].{key} must be a boolean"
        raise ContractError(msg)
    return value


def section(table: Mapping[str, object], name: str, key: str) -> Mapping[str, object]:
    """Return a nested table, rejecting any other type."""
    value = table[key]
    if not isinstance(value, dict):
        msg = f"[{name}].{key} must be a table"
        raise ContractError(msg)
    return value


@dataclass(frozen=True)
class FuseOffsets:
    """Positions of the fuses in the readback array."""

    bodcfg_offset: int
    codesize_offset: int
    bootsize_offset: int


@dataclass(frozen=True)
class SdLayout:
    """Raw SD geometry primitives; slot sizes derive from the role's app region."""

    sector_bytes: int
    raw_partition_type: int


@dataclass(frozen=True)
class PeripheralPower:
    """Receiver rail requests from the canonical constraint."""

    lora: bool
    sd: bool
    gnss: bool


@dataclass(frozen=True)
class Pins:
    """Pin names of one board; optional pins exist only on boards that wire them."""

    mosi: str
    miso: str
    sck: str
    cs: str
    rst: str
    irq: str
    dio1: str
    enable: str | None
    sd_cs: str | None
    sd_enable: str | None
    sd_detect: str | None
    led1: str | None
    led2: str | None
    gps_enable: str | None


@dataclass(frozen=True)
class Board:
    """Immutable wiring of one role's board."""

    spi_route: str
    node_address: int
    radio_enable_active_level: int | None
    pins: Pins


@dataclass(frozen=True)
class RoleMemory:
    """Flash regions and fuse values derived for one device role."""

    boot_region: FlashRegion | None
    app_region: FlashRegion
    image_source: FlashRegion | None
    bootsize_fuse: int
    codesize_fuse: int
    has_sd: bool
    has_bootloader: bool
    board: Board


@dataclass(frozen=True)
class Contract:
    """Everything tools may read from the canonical contract."""

    fingerprint: str
    upstream_commit: str
    geometry: FlashGeometry
    receiver: RoleMemory
    gateway: RoleMemory
    fuses: FuseOffsets
    sd: SdLayout
    power: PeripheralPower
    led_slow_ms: int
    led_fast_ms: int
    anti_rollback: bool
    raw_config: Mapping[str, object]
    raw_constraint: Mapping[str, object]
