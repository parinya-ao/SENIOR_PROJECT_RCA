"""Shared flash geometry values reject impossible regions and pad by page."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tools.core.errors import ContractError
from tools.core.geometry import FlashGeometry, FlashRegion
from tools.core.identity import DeviceIdentity, DeviceRole

GEOMETRY = FlashGeometry(flash_bytes=131072, page_bytes=512, erased_byte=0xFF)


def test_receiver_application_region_size() -> None:
    """The Receiver application window is 104 KiB."""
    assert FlashRegion(0x6000, 0x20000).size == 106496


@pytest.mark.parametrize(("start", "end"), [(5, 5), (10, 4), (-1, 8)])
def test_impossible_region_rejected(start: int, end: int) -> None:
    """Empty, reversed and negative regions are configuration errors."""
    with pytest.raises(ContractError):
        FlashRegion(start, end)


def test_region_containment() -> None:
    """Containment is inclusive at the start and exclusive at the end."""
    outer = FlashRegion(0x6000, 0x20000)
    assert outer.contains(FlashRegion(0x6000, 0x20000))
    assert not outer.contains(FlashRegion(0x5E00, 0x6200))
    assert not outer.contains(FlashRegion(0x1FE00, 0x20001))


@given(st.integers(1, 2**17))
def test_padding_is_page_aligned_and_minimal(size: int) -> None:
    """Padding reaches the next page boundary and never adds a full page."""
    padded = GEOMETRY.padded(size)
    assert padded % 512 == 0
    assert 0 <= padded - size < 512
    assert GEOMETRY.pages(size) == padded // 512


def test_geometry_rejects_unaligned_flash() -> None:
    """Flash capacity must be a whole number of pages."""
    with pytest.raises(ContractError):
        FlashGeometry(flash_bytes=1000, page_bytes=512, erased_byte=0xFF)


def test_identity_role_is_a_closed_set() -> None:
    """Only the two FOTA roles exist."""
    assert {role.value for role in DeviceRole} == {"receiver", "gateway"}
    identity = DeviceIdentity(DeviceRole.GATEWAY, "usb-1", "1e970a", "SN")
    assert identity.role is DeviceRole.GATEWAY
