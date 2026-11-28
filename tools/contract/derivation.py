"""Derive per-role Flash regions and fuse values from primitive constraints."""

from collections.abc import Mapping

from tools.contract.schema import RoleMemory, integer, require_keys
from tools.core.errors import ContractError
from tools.core.geometry import FlashGeometry, FlashRegion

FUSE_MAX = 0xFF
_ROLE_KEYS = frozenset({"has_bootloader", "has_sd", "boot_pages", "code_pages"})
_GATEWAY_KEYS = frozenset({"embedded_image_address", "embedded_image_end_exclusive"})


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
    )
