"""The lab image is written only under the exact approval of its bytes and target."""

from pathlib import Path

import pytest

from tests.fixtures import hexbuilder
from tools import fota_lab
from tools.fota_hil import digest

IMAGE = {address: 0x5A for address in range(0, 600)}


def _hex(tmp_path: Path, memory: dict[int, int]) -> Path:
    path = tmp_path / "lab.hex"
    path.write_text(hexbuilder.image(memory))
    return path


def test_plan_binds_the_image_digest_and_a_page_rounded_range(tmp_path: Path) -> None:
    """A different image or length is a different approval."""
    first = fota_lab.lab_plan(_hex(tmp_path, IMAGE))
    assert first["write"] == [0, 1024]
    other = fota_lab.lab_plan(_hex(tmp_path, {**IMAGE, 7: 0x00}))
    assert digest(dict(first)) != digest(dict(other))


def test_flash_refuses_a_wrong_approval_before_touching_hardware(tmp_path: Path) -> None:
    """No programmer command is issued without the exact digest."""
    seen: list[tuple[str, str, str]] = []
    with pytest.raises(PermissionError):
        fota_lab.flash_lab(lambda *item: seen.append(item), "0" * 64, _hex(tmp_path, IMAGE))
    assert seen == []
