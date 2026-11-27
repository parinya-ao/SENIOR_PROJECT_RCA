"""Classify AVR DA fuse-selected Flash regions without granting write access."""

from dataclasses import asdict, dataclass
from enum import StrEnum

_MAX_FUSE_BYTE = 0xFF
_SUPPORTED_DEVICE = "AVR128DA28"
_READBACK_ACCESSIBLE = "READBACK_ACCESSIBLE"


class Section(StrEnum):
    """Hardware sections in increasing byte-address order."""

    BOOT = "BOOT"
    APPCODE = "APPCODE"
    APPDATA = "APPDATA"


class LayoutStatus(StrEnum):
    """Whether the observed geometry can be classified."""

    VALID = "FUSE_LAYOUT_VALID"
    INCOMPATIBLE = "FUSE_LAYOUT_INCOMPATIBLE"


class FotaStatus(StrEnum):
    """Whether live layout evidence permits a distinct APPCODE region."""

    READY = "FOTA_LAYOUT_READY"
    NOT_READY = "FOTA_LAYOUT_NOT_READY"


@dataclass(frozen=True)
class FlashRegion:
    """Nonempty half-open Flash span measured in bytes."""

    start: int
    end_exclusive: int

    def contains(self, start: int, end: int) -> bool:
        """Check that the entire nonempty span belongs to this section."""
        return self.start <= start < end <= self.end_exclusive


@dataclass(frozen=True)
class FlashLayout:
    """Fuse-derived regions and readiness classification for one target."""

    page_bytes: int
    fuse_status: LayoutStatus
    fota_status: FotaStatus = FotaStatus.NOT_READY
    boot: FlashRegion | None = None
    appcode: FlashRegion | None = None
    appdata: FlashRegion | None = None
    bootsize_pages: int = 0
    codesize_pages: int = 0

    def region(self, section: Section) -> FlashRegion | None:
        """Look up a section, returning None when the fuses leave it empty."""
        return {
            Section.BOOT: self.boot,
            Section.APPCODE: self.appcode,
            Section.APPDATA: self.appdata,
        }[section]

    def to_dict(self) -> dict[str, object]:
        """Serialize the same hardware regions used to check write spans."""
        return {
            "page_bytes": self.page_bytes,
            "bootsize_pages": self.bootsize_pages,
            "codesize_pages": self.codesize_pages,
            "fuse_status": self.fuse_status.value,
            "fota_status": self.fota_status.value,
            "sections": {
                section.value: asdict(region)
                for section in Section
                if (region := self.region(section)) is not None
            },
            "detail": "BOOTSIZE=0x00 assigns all Flash to BOOT"
            if self.boot and self.appcode is None and self.appdata is None
            else self.fuse_status.value,
        }


def calculate_flash_layout(  # noqa: PLR0913 -- Independent fuse and geometry inputs.
    *,
    device_model: str,
    flash_bytes: int,
    page_bytes: int,
    bootsize_pages: int,
    codesize_pages: int,
    protection_state: str = "UNKNOWN",
) -> FlashLayout:
    """Apply Microchip AN3341 Table 2-1 to AVR128DA28 byte addresses."""
    if (
        device_model != _SUPPORTED_DEVICE
        or page_bytes <= 0
        or flash_bytes <= 0
        or flash_bytes % page_bytes
        or not all(
            type(pages) is int
            and 0 <= pages <= _MAX_FUSE_BYTE
            and pages * page_bytes <= flash_bytes
            for pages in (bootsize_pages, codesize_pages)
        )
    ):
        return FlashLayout(
            page_bytes,
            LayoutStatus.INCOMPATIBLE,
            bootsize_pages=bootsize_pages,
            codesize_pages=codesize_pages,
        )

    if bootsize_pages == 0:
        return FlashLayout(
            page_bytes,
            LayoutStatus.VALID,
            boot=FlashRegion(0, flash_bytes),
            codesize_pages=codesize_pages,
        )

    boot_end = bootsize_pages * page_bytes
    code_end = flash_bytes if codesize_pages == 0 else max(boot_end, codesize_pages * page_bytes)
    appcode = FlashRegion(boot_end, code_end) if boot_end < code_end else None
    return FlashLayout(
        page_bytes,
        LayoutStatus.VALID,
        FotaStatus.READY
        if appcode and protection_state == _READBACK_ACCESSIBLE
        else FotaStatus.NOT_READY,
        boot=FlashRegion(0, boot_end),
        appcode=appcode,
        appdata=FlashRegion(code_end, flash_bytes) if code_end < flash_bytes else None,
        bootsize_pages=bootsize_pages,
        codesize_pages=codesize_pages,
    )


def validate_image_range(
    layout: FlashLayout, section: Section, start: int, end: int
) -> tuple[bool, str]:
    """Check an unrounded image span against the declared hardware section."""
    region = layout.region(section)
    if layout.fuse_status is not LayoutStatus.VALID or region is None:
        return False, "no valid fuse-selected section"
    if not region.contains(start, end):
        return False, "image crosses section boundary or is empty"
    return True, "image lies within the section"


def page_write_range(
    layout: FlashLayout, section: Section, start: int, end: int
) -> tuple[int, int] | None:
    """Round an image to whole pages only when all touched pages fit the section."""
    if not validate_image_range(layout, section, start, end)[0]:
        return None
    page = layout.page_bytes
    first = start // page * page
    last = (end + page - 1) // page * page
    return (first, last) if validate_image_range(layout, section, first, last)[0] else None
