"""Tests for the FOTA build's independent artifact verification."""

import pytest

from tools.config.fota_artifacts import LoadRange, image_bytes, validate_loads


def test_image_has_erased_gaps_and_separate_rounded_write_range() -> None:
    """Use the linked address as offset zero and leave flash holes erased."""
    loads = [LoadRange(".text", 0x6000, 4, 0), LoadRange(".data", 0x6200, 1, 4)]
    memory = validate_loads(loads, b"abcdX", 0x6000, 0x20000, 512)
    binary, padded = image_bytes(memory, 0x6000, 512)
    assert binary == b"abcd" + b"\xff" * 508 + b"X"
    assert padded == binary + b"\xff" * 511


@pytest.mark.parametrize("name", [".data", ".bootloader"])
def test_load_crossing_boot_end_is_rejected(name: str) -> None:
    """Check each load address rather than total used Flash."""
    loads = [LoadRange(".text", 0, 4, 0), LoadRange(name, 0x5FFF, 2, 4)]
    with pytest.raises(ValueError, match=name):
        validate_loads(loads, b"abcdef", 0, 0x6000, 512)


def test_overlapping_load_sections_are_rejected() -> None:
    """An ELF must describe a single unambiguous byte at each load address."""
    loads = [LoadRange(".text", 0x6000, 4, 0), LoadRange(".data", 0x6003, 2, 4)]
    with pytest.raises(ValueError, match="overlap"):
        validate_loads(loads, b"abcdef", 0x6000, 0x20000, 512)
