"""Flash regions and page geometry derived from the canonical contract."""

from dataclasses import dataclass

from tools.core.errors import ContractError

_MAX_BYTE = 0xFF


@dataclass(frozen=True)
class FlashRegion:
    """A half-open byte range ``[start, end)`` in Flash or image storage."""

    start: int
    end: int

    def __post_init__(self) -> None:
        """Reject negative, empty and reversed ranges."""
        if self.start < 0 or self.end <= self.start:
            msg = f"invalid flash region [0x{self.start:X}, 0x{self.end:X})"
            raise ContractError(msg)

    @property
    def size(self) -> int:
        """Return the region length in bytes."""
        return self.end - self.start

    def contains(self, other: FlashRegion) -> bool:
        """Return whether ``other`` lies wholly inside this region."""
        return self.start <= other.start and other.end <= self.end


@dataclass(frozen=True)
class FlashGeometry:
    """Device Flash capacity, erase page size and erased-cell value."""

    flash_bytes: int
    page_bytes: int
    erased_byte: int

    def __post_init__(self) -> None:
        """Reject geometry that cannot describe a real Flash array."""
        if (
            self.page_bytes <= 0
            or self.flash_bytes <= 0
            or self.flash_bytes % self.page_bytes
            or not 0 <= self.erased_byte <= _MAX_BYTE
        ):
            msg = "flash geometry must be whole pages with a byte-sized erased value"
            raise ContractError(msg)

    def pages(self, size: int) -> int:
        """Return the number of pages needed to hold ``size`` bytes."""
        return -(-size // self.page_bytes)

    def padded(self, size: int) -> int:
        """Return ``size`` rounded up to a whole page."""
        return self.pages(size) * self.page_bytes
