"""Target fuse bytes use the contract's offsets and derived page counts."""

from pathlib import Path

from tools import fota_hil
from tools.generation import protocol as fota_config

ROOT = Path(__file__).resolve().parents[2]


def test_target_fuses_follow_contract_offsets() -> None:
    """Only the CODESIZE and BOOTSIZE offsets change; BOOTSIZE is 48 pages."""
    config = fota_config.load(ROOT / "config/config.toml")
    legacy = bytes(range(16))
    target = fota_hil._target_fuses(legacy, config)
    offsets = config["fuses"]
    assert (offsets["codesize_offset"], offsets["bootsize_offset"]) == (7, 8)
    assert target[7] == 0
    assert target[8] == 0x30
    assert [i for i in range(16) if target[i] != legacy[i]] == [7, 8]


def test_fuse_offsets_are_not_module_constants() -> None:
    """The module must not carry its own copy of the offsets."""
    assert not hasattr(fota_hil, "FUSE_CODESIZE")
    assert not hasattr(fota_hil, "FUSE_BOOTSIZE")
