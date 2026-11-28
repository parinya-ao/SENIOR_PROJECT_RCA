"""Derive per-role Flash regions and fuse values from primitive constraints."""

import re
from collections.abc import Mapping

from tools.contract.schema import Board, Pins, RoleMemory, integer, require_keys, section
from tools.core.errors import ContractError
from tools.core.geometry import FlashGeometry, FlashRegion

FUSE_MAX = 0xFF
_ROLE_KEYS = frozenset({"has_bootloader", "has_sd", "boot_pages", "code_pages", "board"})
_GATEWAY_KEYS = frozenset({"embedded_image_address", "embedded_image_end_exclusive"})
_PIN = re.compile(r"P[ACDF][0-7]")
_ROUTE = re.compile(r"SPI[01]_SWAP_[A-Z0-9_]+")
_REQUIRED_PINS = frozenset({"mosi", "miso", "sck", "cs", "rst", "irq", "dio1"})
_OPTIONAL_PINS = frozenset(
    {"enable", "sd_cs", "sd_enable", "sd_detect", "led1", "led2", "gps_enable"}
)
_BOARD_KEYS = frozenset({"spi_route", "node_address", "pins"})
_SD_PINS = ("sd_cs", "sd_enable", "sd_detect")


def _pin(name: str, table: Mapping[str, object], key: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or _PIN.fullmatch(value) is None:
        msg = f"{name}.{key} is not a PORTA/C/D/F pin"
        raise ContractError(msg)
    return value


def derive_board(name: str, role: Mapping[str, object], *, has_sd: bool) -> Board:
    """Validate one role's wiring; the exporter's pydantic schema is the first gate."""
    table = section(role, name, "board")
    where = f"{name}.board"
    require_keys(table, where, _BOARD_KEYS, frozenset({"radio_enable_active_level"}))
    pin_table = section(table, where, "pins")
    require_keys(pin_table, f"{where}.pins", _REQUIRED_PINS, _OPTIONAL_PINS)
    route = table["spi_route"]
    if not isinstance(route, str) or _ROUTE.fullmatch(route) is None:
        msg = f"{where}.spi_route is not an SPI swap name"
        raise ContractError(msg)

    def mandatory(key: str) -> str:
        value = _pin(f"{where}.pins", pin_table, key)
        if value is None:
            msg = f"{where}.pins.{key} is required"
            raise ContractError(msg)
        return value

    def optional(key: str) -> str | None:
        return _pin(f"{where}.pins", pin_table, key)

    pins = Pins(
        mosi=mandatory("mosi"),
        miso=mandatory("miso"),
        sck=mandatory("sck"),
        cs=mandatory("cs"),
        rst=mandatory("rst"),
        irq=mandatory("irq"),
        dio1=mandatory("dio1"),
        enable=optional("enable"),
        sd_cs=optional("sd_cs"),
        sd_enable=optional("sd_enable"),
        sd_detect=optional("sd_detect"),
        led1=optional("led1"),
        led2=optional("led2"),
        gps_enable=optional("gps_enable"),
    )
    used = [value for value in vars(pins).values() if value is not None]
    if len(set(used)) != len(used):
        msg = f"{where} assigns one pin to two functions"
        raise ContractError(msg)
    level = table.get("radio_enable_active_level")
    if (pins.enable is None) != (level is None) or level not in (None, 0, 1):
        msg = f"{where} radio enable pin and active level go together"
        raise ContractError(msg)
    if level is not None and not isinstance(level, int):
        msg = f"{where}.radio_enable_active_level must be 0 or 1"
        raise ContractError(msg)
    if has_sd != all(getattr(pins, key) for key in _SD_PINS) or (
        not has_sd and any(getattr(pins, key) for key in _SD_PINS)
    ):
        msg = f"{where} SD pins must exist exactly when has_sd"
        raise ContractError(msg)
    return Board(route, integer(table, where, "node_address"), level, pins)


def derive_role(
    name: str, role: Mapping[str, object], geometry: FlashGeometry, *, embedded: bool
) -> RoleMemory:
    """Return the memory map of one role; ``embedded`` roles carry an image window."""
    require_keys(role, f"roles.{name}", _ROLE_KEYS, _GATEWAY_KEYS if embedded else frozenset())
    boot_pages = integer(role, f"roles.{name}", "boot_pages")
    code_pages = integer(role, f"roles.{name}", "code_pages")
    has_boot, has_sd = role["has_bootloader"], role["has_sd"]
    if not isinstance(has_boot, bool) or not isinstance(has_sd, bool):
        msg = f"roles.{name} flags must be booleans"
        raise ContractError(msg)
    if has_boot != (boot_pages > 0) or not 0 <= boot_pages <= FUSE_MAX or code_pages != 0:
        msg = f"roles.{name} boot geometry contradicts has_bootloader"
        raise ContractError(msg)
    boot_bytes = boot_pages * geometry.page_bytes
    if boot_bytes >= geometry.flash_bytes:
        msg = f"roles.{name} bootloader leaves no application space"
        raise ContractError(msg)
    source = None
    if embedded:
        start = integer(role, f"roles.{name}", "embedded_image_address")
        end = integer(role, f"roles.{name}", "embedded_image_end_exclusive")
        if end > geometry.flash_bytes:
            msg = f"roles.{name} embedded image exceeds Flash"
            raise ContractError(msg)
        source = FlashRegion(start, end)
    return RoleMemory(
        boot_region=FlashRegion(0, boot_bytes) if boot_pages else None,
        app_region=FlashRegion(boot_bytes, geometry.flash_bytes),
        image_source=source,
        bootsize_fuse=boot_pages,
        codesize_fuse=code_pages,
        has_sd=has_sd,
        has_bootloader=has_boot,
        board=derive_board(name, role, has_sd=has_sd),
    )
