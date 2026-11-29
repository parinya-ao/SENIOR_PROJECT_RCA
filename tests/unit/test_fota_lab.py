"""The lab image is written only under the exact approval of its bytes and target."""

from pathlib import Path

import pytest

from tests.fixtures import hexbuilder
from tools import fota_backup, fota_lab
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import load_hardware_registry
from tools.fota_hil import digest

IMAGE = {address: 0x5A for address in range(0, 600)}


def _hex(tmp_path: Path, memory: dict[int, int]) -> Path:
    path = tmp_path / "lab.hex"
    path.write_text(hexbuilder.image(memory))
    return path


def _root(tmp_path: Path, flash: bytes = b"\xff") -> Path:
    serial = load_hardware_registry()[DeviceRole.TRACKER].serial_number.hex()
    folder = tmp_path / "backups" / serial
    folder.mkdir(parents=True)
    for name in fota_backup.MEMORIES:
        (folder / f"{name}.bin").write_bytes(flash if name == "flash" else b"\x00")
    return tmp_path / "backups"


def test_plan_binds_the_image_digest_and_a_page_rounded_range(tmp_path: Path) -> None:
    """A different image or length is a different approval."""
    root = _root(tmp_path)
    first = fota_lab.lab_plan(_hex(tmp_path, IMAGE), root)
    assert first["write"] == [0, 1024]
    other = fota_lab.lab_plan(_hex(tmp_path, {**IMAGE, 7: 0x00}), root)
    assert digest(dict(first)) != digest(dict(other))


def test_flash_refuses_a_wrong_approval_before_touching_hardware(tmp_path: Path) -> None:
    """No programmer command is issued without the exact digest."""
    seen: list[tuple[str, str, str]] = []
    with pytest.raises(PermissionError):
        fota_lab.flash_lab(
            lambda *item: seen.append(item), "0" * 64, _hex(tmp_path, IMAGE), _root(tmp_path)
        )
    assert seen == []


def test_plan_states_the_erase_boundaries_and_forbids_chip_erase(tmp_path: Path) -> None:
    """The approval shows exactly which pages are erased."""
    plan = fota_lab.lab_plan(_hex(tmp_path, IMAGE), _root(tmp_path))
    assert plan["erase"] == {"scope": "pages", "first_page": 0, "last_page": 1, "chip_erase": False}


def test_plan_changes_when_the_board_state_changes(tmp_path: Path) -> None:
    """A different backed-up state is a different approval."""
    image = _hex(tmp_path, IMAGE)
    first = fota_lab.lab_plan(image, _root(tmp_path / "a"))
    other = fota_lab.lab_plan(image, _root(tmp_path / "b", flash=b"\x01"))
    assert digest(dict(first)) != digest(dict(other))


def test_plan_is_blocked_without_a_backup(tmp_path: Path) -> None:
    """No stored backup, no plan."""
    with pytest.raises(FileNotFoundError):
        fota_lab.lab_plan(_hex(tmp_path, IMAGE), tmp_path / "none")


def test_plan_carries_the_hash_of_flash_outside_the_write_range(tmp_path: Path) -> None:
    """The executor's baseline check needs the backed-up Flash outside the pages to be written."""
    plan = fota_lab.lab_plan(_hex(tmp_path, IMAGE), _root(tmp_path))
    assert len(plan["baseline"]["flash_outside"]) == 64
